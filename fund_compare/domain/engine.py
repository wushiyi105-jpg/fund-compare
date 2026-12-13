"""Business orchestration for fund_compare: hard facts, model comparison, confirm, export."""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any

from fund_compare.domain.analysis import FactInputError, compute_hard_facts, normalize_focus
from fund_compare.domain.model import (
    ARTIFACT_KIND,
    MODEL_TASK,
    ModelConfigError,
    ModelOutputError,
    ModelTransportError,
    chat_json,
    model_status,
    now_iso,
    request_model_compare,
    validate_model_output,
)
from fund_compare.domain.plan import (
    PlanError,
    PlanStepLimitError,
    run_plan,
    validate_explanations,
    validate_narrative,
    validate_plan,
)
from fund_compare.domain.render import render_markdown
from fund_compare.domain.store import (
    StoreError,
    get_by_case,
    get_by_id,
    list_recent,
    save_card,
    stats,
)
from fund_compare.domain.tools import TOOL_STEP_LIMIT, TOOL_VERSION, build_registry

REQUIRED_FIELDS = ("case_id", "title", "context", "facts", "sources", "user_focus")


class CaseValidationError(ValueError):
    """Raised when an input case misses required facts or sources."""


def load_case(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise CaseValidationError("case root 必须是 JSON 对象")
    return data


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CaseValidationError(f"{field} 必须是非空字符串")
    return value.strip()


def validate_case(case: dict[str, Any]) -> None:
    for field in REQUIRED_FIELDS:
        if field not in case:
            raise CaseValidationError(f"missing field: {field}")
    for field in ("case_id", "title", "context"):
        _text(case[field], field)
    if not isinstance(case["facts"], dict) or not case["facts"]:
        raise CaseValidationError("facts 必须是非空对象")
    sources = case["sources"]
    if not isinstance(sources, list) or not sources:
        raise CaseValidationError("sources 必须是非空数组")
    for index, source in enumerate(sources):
        if not isinstance(source, dict):
            raise CaseValidationError(f"sources[{index}] 必须是对象")
        _text(source.get("id"), f"sources[{index}].id")
        _text(source.get("name"), f"sources[{index}].name")
        _text(source.get("version"), f"sources[{index}].version")
    try:
        normalize_focus(case["user_focus"])
    except FactInputError as exc:
        raise CaseValidationError(str(exc)) from exc


def canonical_digest(case: dict[str, Any]) -> str:
    payload = json.dumps(case, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def source_refs(case: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {
            "id": item["id"].strip(),
            "name": item["name"].strip(),
            "version": item["version"].strip(),
            "note": str(item.get("note", "")).strip(),
        }
        for item in case["sources"]
    ]


def _facts(case: dict[str, Any]) -> dict[str, Any]:
    try:
        return compute_hard_facts(case)
    except FactInputError as exc:
        raise CaseValidationError(str(exc)) from exc


def build_draft(case: dict[str, Any]) -> dict[str, Any]:
    validate_case(case)
    hard_facts = _facts(case)
    return {
        "schema_version": "0.2",
        "case_id": case["case_id"].strip(),
        "status": "facts_ready",
        "stage": "base",
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "model_status": model_status(),
        "input_sha256": canonical_digest(case),
        "source_refs": source_refs(case),
        "hard_facts": hard_facts,
        "notice": (
            "硬事实已由规则复算；运行模型后才会生成同类基金差异对照卡。"
            "未配置模型、超时或非法输出时不会产生正式对照卡。"
        ),
    }


def run_model_compare(case: dict[str, Any]) -> dict[str, Any]:
    validate_case(case)
    hard_facts = _facts(case)
    result = request_model_compare(hard_facts)
    return {
        "schema_version": "0.2",
        "case_id": case["case_id"].strip(),
        "status": "model_compared",
        "stage": "base",
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "input_sha256": canonical_digest(case),
        "source_refs": source_refs(case),
        "hard_facts": hard_facts,
        "model_run": result["model_run"],
        "model_output": result["model_output"],
        "comparison": result["comparison"],
        "input_case": case,
        "notice": (
            "模型结果已通过 schema、优先级、来源和数字校验，但尚未正式保存；"
            "必须由用户显式确认后才写入本地对照卡库。"
        ),
    }


def capability_ledger(
    hard_facts: dict[str, Any], plan: dict[str, Any], review: dict[str, Any]
) -> list[dict[str, Any]]:
    return [
        {
            "capability": "判断",
            "model_role": "结合用户关注点，从候选差异中选择 2-6 项并给出 1-5 优先级",
            "guard": "差异必须来自 candidates；覆盖至少一个用户关注点；数字逐字来自硬事实",
            "evidence": {
                "selected": [item["difference_id"] for item in review["items"]],
                "candidate_count": review["candidate_count"],
            },
        },
        {
            "capability": "解释",
            "model_role": "解释差异为何重要、取舍与不确定性，并说明来源如何支持",
            "guard": (
                "why_it_matters/tradeoff/source_note 长度上限；"
                "explanations 与所选差异一一对应"
            ),
            "evidence": {"explanations": len(review.get("explanations", []))},
        },
        {
            "capability": "生成",
            "model_role": "生成摘要、逐项解释与叙述段落",
            "guard": "summary ≤600 字；narrative 200-1200 字须逐条提到所选差异；禁用推荐类表述",
            "evidence": {"summary_chars": len(review["summary"])},
        },
        {
            "capability": "规划",
            "model_role": "先选工具查档案/指标/差异/证据，再决定是否收敛出卡",
            "guard": (
                f"仅 {TOOL_VERSION} 注册表内工具；{TOOL_STEP_LIMIT} 步上限；"
                "final 前至少一次成功工具调用；未知工具与非法参数可重试"
            ),
            "evidence": {
                "step_count": plan["step_count"],
                "tool_call_count": plan["tool_call_count"],
                "failed_tool_count": plan["failed_tool_count"],
            },
        },
    ]


def run_agent_compare(case: dict[str, Any]) -> dict[str, Any]:
    """Judge → explain → generate → plan, all inside one runtime-model task."""
    validate_case(case)
    hard_facts = _facts(case)
    registry = build_registry(hard_facts)
    result = run_plan(hard_facts, registry, chat_json)
    raw_output = result["raw_output"]
    review = validate_model_output(raw_output, hard_facts)
    review = {
        **review,
        "explanations": result["explanations"],
        "narrative": result["narrative"],
    }
    status = model_status()
    plan = result["plan"]
    prompt_digest = hashlib.sha256(
        json.dumps(
            {"case": hard_facts["hard_facts_sha256"], "tools": registry.specs()},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    run = {
        "run_id": str(uuid.uuid4()),
        "provider": "openai-compatible",
        "model": status.get("model", "unknown"),
        "host": status.get("host", "unknown"),
        "request_sha256": prompt_digest,
        "output_sha256": review["output_sha256"],
        "created_at": now_iso(),
        "temperature": 0,
        "mode": "agent",
        "plan_sha256": plan["plan_sha256"],
        "step_count": plan["step_count"],
        "tool_call_count": plan["tool_call_count"],
    }
    return {
        "schema_version": "0.3",
        "case_id": case["case_id"].strip(),
        "status": "model_compared",
        "stage": "agent",
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "input_sha256": canonical_digest(case),
        "source_refs": source_refs(case),
        "hard_facts": hard_facts,
        "model_run": run,
        "model_output": raw_output,
        "comparison": review,
        "explanations": result["explanations"],
        "narrative": result["narrative"],
        "plan": plan,
        "input_case": case,
        "capabilities": capability_ledger(hard_facts, plan, review),
        "notice": (
            "运行时模型先查工具再出卡：选择差异、解释取舍、生成叙述均由模型完成，"
            "费率、回撤、夏普、占比与规模由规则复算。尚未保存，需用户显式确认。"
            "不构成选基建议或投资建议。"
        ),
    }


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ModelOutputError(message)


def _hard_facts_digest(hard_facts: dict[str, Any]) -> str:
    payload = {key: value for key, value in hard_facts.items() if key != "hard_facts_sha256"}
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()


def confirm_card(document: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    required = (
        "case_id",
        "status",
        "stage",
        "input_sha256",
        "source_refs",
        "hard_facts",
        "model_run",
        "model_output",
        "input_case",
    )
    for key in required:
        if key not in document:
            raise ModelOutputError(f"对照文件缺少字段: {key}")
    _require(document["status"] == "model_compared", "只能确认 model_compared 状态的结果")
    stage = document["stage"]
    _require(stage in {"base", "agent"}, "stage 必须是 base 或 agent")
    case_id = document["case_id"]
    _require(isinstance(case_id, str) and bool(case_id.strip()), "case_id 无效")
    input_sha = document["input_sha256"]
    _require(isinstance(input_sha, str) and len(input_sha) == 64, "input_sha256 无效")
    hard_facts = document["hard_facts"]
    _require(isinstance(hard_facts, dict), "hard_facts 无效")
    _require(
        isinstance(hard_facts.get("hard_facts_sha256"), str)
        and len(hard_facts["hard_facts_sha256"]) == 64,
        "hard_facts_sha256 无效",
    )
    case = document["input_case"]
    try:
        validate_case(case)
        recomputed = _facts(case)
    except CaseValidationError as exc:
        raise ModelOutputError(f"input_case 无法复算: {exc}") from exc
    _require(canonical_digest(case) == input_sha, "input_case 与 input_sha256 不一致")
    _require(source_refs(case) == document["source_refs"], "input_case 与来源引用不一致")
    _require(recomputed == hard_facts, "确认前硬事实被修改")
    _require(
        hard_facts["hard_facts_sha256"] == _hard_facts_digest(hard_facts),
        "确认前硬事实被修改",
    )

    model_output = document["model_output"]
    _require(isinstance(model_output, dict), "model_output 必须是对象")
    normalized = validate_model_output(model_output, hard_facts)
    if stage == "agent":
        _require(
            set(model_output)
            <= {"summary", "items", "explanations", "narrative", "action", "reason"},
            "agent model_output 含未授权字段",
        )
        _require(model_output.get("action") == "final", "agent model_output 必须来自 final")
        selected = [item["difference_id"] for item in normalized["items"]]
        explanations = validate_explanations(
            model_output.get("explanations"), selected, hard_facts
        )
        narrative = validate_narrative(model_output.get("narrative"), selected, hard_facts)
        _require(
            document.get("explanations") == explanations,
            "顶层 explanations 与模型输出不一致，拒绝保存未经校验的解释",
        )
        _require(
            document.get("narrative") == narrative,
            "顶层 narrative 与模型输出不一致，拒绝保存未经校验的正文",
        )
        plan = document.get("plan")
        _require(isinstance(plan, dict), "agent 对照卡缺少 plan")
        registry = build_registry(hard_facts)
        try:
            validate_plan(plan, registry, selected, hard_facts)
        except PlanError as exc:
            raise ModelOutputError(str(exc)) from exc
        run = document["model_run"]
        _require(isinstance(run, dict), "model_run 无效")
        _require(run.get("plan_sha256") == plan.get("plan_sha256"), "plan 在确认前被修改")
        _require(run.get("step_count") == plan.get("step_count"), "step_count 在确认前被修改")
        _require(
            run.get("tool_call_count") == plan.get("tool_call_count"),
            "tool_call_count 在确认前被修改",
        )
        agent_fields = {
            "explanations": explanations,
            "narrative": narrative,
            "plan": plan,
            "capabilities": capability_ledger(hard_facts, plan, normalized),
        }
    else:
        for key in ("plan", "explanations", "narrative"):
            _require(not document.get(key), f"base 复核不得携带 {key}")
        _require(
            set(model_output) <= {"summary", "items"},
            "base model_output 含未授权字段",
        )
        agent_fields = {}
    run = document["model_run"]
    _require(isinstance(run, dict), "model_run 无效")
    for key in ("run_id", "model", "host", "request_sha256", "output_sha256", "created_at"):
        _require(key in run, f"model_run 缺少 {key}")
    _require(run["output_sha256"] == normalized["output_sha256"], "模型输出在确认前被修改")
    sources = document["source_refs"]
    _require(isinstance(sources, list) and bool(sources), "source_refs 无效")
    for index, source in enumerate(sources):
        _require(
            isinstance(source, dict)
            and isinstance(source.get("id"), str)
            and isinstance(source.get("name"), str)
            and isinstance(source.get("version"), str),
            f"source_refs[{index}] 无效",
        )
    final = {
        "schema_version": "0.3" if stage == "agent" else "0.2",
        "case_id": case_id.strip(),
        "status": "confirmed",
        "stage": stage,
        "artifact_kind": ARTIFACT_KIND,
        "input_sha256": input_sha,
        "source_refs": sources,
        "hard_facts": hard_facts,
        "input_case": case,
        "model_run": run,
        "model_output": model_output,
        "comparison": normalized,
        **agent_fields,
        "notice": (
            "本对照卡由硬规则和运行时模型共同生成；费率、回撤、夏普、占比与规模由规则复算，"
            "模型负责结合用户关注点选择差异、解释取舍与来源。不构成选基建议或投资建议。"
        ),
    }
    return save_card(final)


def load_document(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ModelOutputError("对照文件根必须是 JSON 对象")
    return data


def artifact_dir() -> Path:
    configured = os.getenv("FUND_COMPARE_ARTIFACT_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.cwd() / "artifacts"


def write_artifacts(document: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_case = "".join(
        ch if ch.isalnum() or ch in "-_" else "_" for ch in document["case_id"]
    )[:80] or "case"
    stem = f"{safe_case}-差异对照卡"
    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"
    json_path.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    md_path.write_text(render_markdown(document), encoding="utf-8", newline="\n")
    return json_path, md_path


def get_card(case_id: str) -> dict[str, Any] | None:
    return get_by_case(case_id)


def get_card_by_id(record_id: str) -> dict[str, Any] | None:
    return get_by_id(record_id)


__all__ = [
    "ARTIFACT_KIND",
    "CaseValidationError",
    "FactInputError",
    "MODEL_TASK",
    "ModelConfigError",
    "ModelOutputError",
    "ModelTransportError",
    "PlanError",
    "PlanStepLimitError",
    "StoreError",
    "artifact_dir",
    "build_draft",
    "canonical_digest",
    "capability_ledger",
    "confirm_card",
    "get_card",
    "get_card_by_id",
    "list_recent",
    "load_case",
    "load_document",
    "model_status",
    "run_agent_compare",
    "run_model_compare",
    "source_refs",
    "stats",
    "validate_case",
    "write_artifacts",
]
