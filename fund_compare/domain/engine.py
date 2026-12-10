"""Business orchestration for fund_compare: hard facts, model comparison, confirm, export."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from fund_compare.domain.analysis import FactInputError, compute_hard_facts, normalize_focus
from fund_compare.domain.model import (
    ARTIFACT_KIND,
    MODEL_TASK,
    ModelConfigError,
    ModelOutputError,
    ModelTransportError,
    model_status,
    request_model_compare,
    validate_model_output,
)
from fund_compare.domain.render import render_markdown
from fund_compare.domain.store import StoreError, get_by_case, get_by_id, save_card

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
        "notice": (
            "模型结果已通过 schema、优先级、来源和数字校验，但尚未正式保存；"
            "必须由用户显式确认后才写入本地对照卡库。"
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
        "input_sha256",
        "source_refs",
        "hard_facts",
        "model_run",
        "model_output",
    )
    for key in required:
        if key not in document:
            raise ModelOutputError(f"对照文件缺少字段: {key}")
    _require(document["status"] == "model_compared", "只能确认 model_compared 状态的结果")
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
    _require(
        hard_facts["hard_facts_sha256"] == _hard_facts_digest(hard_facts),
        "确认前硬事实被修改",
    )
    normalized = validate_model_output(document["model_output"], hard_facts)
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
        "schema_version": "0.2",
        "case_id": case_id.strip(),
        "status": "confirmed",
        "artifact_kind": ARTIFACT_KIND,
        "input_sha256": input_sha,
        "source_refs": sources,
        "hard_facts": hard_facts,
        "model_run": run,
        "model_output": document["model_output"],
        "comparison": normalized,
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
    "StoreError",
    "artifact_dir",
    "build_draft",
    "canonical_digest",
    "confirm_card",
    "get_card",
    "get_card_by_id",
    "load_case",
    "load_document",
    "model_status",
    "run_model_compare",
    "source_refs",
    "validate_case",
    "write_artifacts",
]
