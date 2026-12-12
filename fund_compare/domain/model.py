"""Runtime OpenAI-compatible comparison call and formal-output guards for fund_compare."""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from fund_compare.domain.analysis import allowed_numbers

MODEL_TASK = "结合用户关注点选择同类基金差异并解释来源"
ARTIFACT_KIND = "同类基金差异对照卡"


class ModelConfigError(ValueError):
    """Raised when the runtime model endpoint is not configured."""


class ModelTransportError(RuntimeError):
    """Raised when the model endpoint cannot be reached or returns non-2xx."""


class ModelOutputError(ValueError):
    """Raised when model output violates schema, references, or numeric guards."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _config() -> dict[str, Any]:
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    model = os.getenv("LLM_MODEL", "").strip()
    if not base_url or not model:
        raise ModelConfigError("未配置运行时模型：需要 LLM_BASE_URL 与 LLM_MODEL")
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ModelConfigError("LLM_BASE_URL 必须是 http(s) 地址")
    try:
        timeout = float(os.getenv("LLM_TIMEOUT", "45"))
    except ValueError as exc:
        raise ModelConfigError("LLM_TIMEOUT 必须是数值") from exc
    if timeout <= 0:
        raise ModelConfigError("LLM_TIMEOUT 必须大于 0")
    return {
        "base_url": base_url.rstrip("/"),
        "model": model,
        "api_key": os.getenv("LLM_API_KEY", ""),
        "timeout": timeout,
        "host": parsed.netloc,
    }


def model_status() -> dict[str, Any]:
    try:
        cfg = _config()
    except ModelConfigError as exc:
        return {"configured": False, "reason": str(exc)}
    return {"configured": True, "model": cfg["model"], "host": cfg["host"]}


def _endpoint(base_url: str) -> str:
    if base_url.endswith("/chat/completions"):
        return base_url
    return base_url + "/chat/completions"


def _request_payload(hard_facts: dict[str, Any]) -> dict[str, Any]:
    system = (
        "你是基金同类横向对照助手，不做选基推荐或收益承诺。只允许从 given candidates "
        "中选择与用户关注点相关的差异；不得新增差异、改写金额/费率/回撤/夏普/占比/规模，"
        "也不得编造来源。输出严格 JSON：summary（字符串，中文，300字以内）、items（数组，"
        "2-6项）。每项含 difference_id（必须来自 candidates）、priority（整数1-5，5最重要）、"
        "why_it_matters（结合用户关注点解释差异为何重要，500字以内）、tradeoff（说明取舍或"
        "不能由差异直接推出的结论，500字以内）、source_note（说明来源如何支持该差异，300字"
        "以内）、source_refs（只能从该 candidate 的 source_ids 选取，非空）、evidence_refs"
        "（只能从该 candidate 的 evidence_refs 选取，非空）。按 priority 从高到低排列。"
        "文本尽量用定性表述；如引用数字，必须逐字来自 hard_facts 的 value 或 display，"
        "不得自行计算新数字。不要输出 markdown。"
    )
    user = {
        "task": MODEL_TASK,
        "formal_artifact": ARTIFACT_KIND,
        "hard_facts": hard_facts,
        "instructions": (
            "硬规则已先计算每只基金的费用、风险、持有人结构、规模与同类排名；"
            "模型只做差异选择、结合关注点解释、取舍说明和来源解释。"
            "若信息不足，不得假设缺失数据；选择保守且可核实的差异。"
        ),
    }
    return {
        "model": _config()["model"],
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(user, ensure_ascii=False, sort_keys=True)},
        ],
    }


def _post_json(payload: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "fund-compare-model-client",
    }
    if cfg["api_key"]:
        headers["Authorization"] = "Bearer " + cfg["api_key"]
    request = urllib.request.Request(
        _endpoint(cfg["base_url"]), data=body, method="POST", headers=headers
    )
    try:
        with urllib.request.urlopen(request, timeout=cfg["timeout"]) as response:
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise ModelTransportError(f"模型端点 HTTP {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ModelTransportError(f"模型端点不可达: {exc}") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ModelOutputError("模型端点返回非 JSON") from exc


def _content(response: dict[str, Any]) -> str:
    try:
        content = response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelOutputError("模型响应缺少 choices[0].message.content") from exc
    if isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False)
    if not isinstance(content, str) or not content.strip():
        raise ModelOutputError("模型 content 为空")
    return content.strip()


def _strip_fence(text: str) -> str:
    if text.startswith("```"):
        lines = text.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return text


def _numeric_values(text: str, hard_facts: dict[str, Any]) -> list[float]:
    clean = text
    for code in sorted(
        {fund["code"] for fund in hard_facts["funds"]}, key=len, reverse=True
    ):
        clean = clean.replace(code, " ")
    for source in hard_facts["sources"]:
        clean = clean.replace(source["id"], " ")
    clean = re.sub(r"[A-Za-z]+", " ", clean)
    values = []
    for token in re.findall(r"\d+(?:\.\d+)?", clean):
        try:
            values.append(float(token))
        except ValueError:
            continue
    return values


def _guard_text(text: str, field: str, hard_facts: dict[str, Any]) -> None:
    allowed = allowed_numbers(hard_facts)
    for value in _numeric_values(text, hard_facts):
        if not any(abs(value - allowed_value) <= 0.005 for allowed_value in allowed):
            raise ModelOutputError(f"{field} 含未经硬事实支持的数字: {value}")


def validate_model_output(output: Any, hard_facts: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(output, dict):
        raise ModelOutputError("模型输出根必须是 JSON 对象")
    summary = output.get("summary")
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 600:
        raise ModelOutputError("summary 必须是非空字符串且不超过 600 字")
    items = output.get("items")
    if not isinstance(items, list) or not (2 <= len(items) <= 6):
        raise ModelOutputError("items 必须是 2-6 项的数组")
    candidates = {item["difference_id"]: item for item in hard_facts["candidates"]}
    selected: set[str] = set()
    selected_focus: set[str] = set()
    normalized = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ModelOutputError(f"items[{index}] 必须是对象")
        difference_id = item.get("difference_id")
        if not isinstance(difference_id, str) or difference_id not in candidates:
            raise ModelOutputError(
                f"items[{index}].difference_id 不在候选差异中: {difference_id!r}"
            )
        if difference_id in selected:
            raise ModelOutputError(f"差异重复选择: {difference_id}")
        selected.add(difference_id)
        candidate = candidates[difference_id]
        selected_focus.add(candidate["focus_key"])
        priority = item.get("priority")
        if isinstance(priority, bool) or not isinstance(priority, (int, float)):
            raise ModelOutputError(f"{difference_id}.priority 必须是 1-5 的整数")
        priority_int = int(priority)
        if priority_int != priority or not (1 <= priority_int <= 5):
            raise ModelOutputError(f"{difference_id}.priority 超出 1-5 或不是整数")
        fields = {}
        limits = {"why_it_matters": 500, "tradeoff": 500, "source_note": 300}
        for field, limit in limits.items():
            value = item.get(field)
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ModelOutputError(f"{difference_id}.{field} 必须是非空字符串且不超过{limit}字")
            fields[field] = value.strip()
            _guard_text(fields[field], f"{difference_id}.{field}", hard_facts)
        _guard_text(summary, "summary", hard_facts)
        source_refs = item.get("source_refs")
        if not isinstance(source_refs, list) or not source_refs:
            raise ModelOutputError(f"{difference_id}.source_refs 必须是非空数组")
        if not set(source_refs).issubset(set(candidate["source_ids"])):
            raise ModelOutputError(f"{difference_id}.source_refs 含未知来源")
        if len(set(source_refs)) != len(source_refs):
            raise ModelOutputError(f"{difference_id}.source_refs 不能重复")
        refs = item.get("evidence_refs")
        if not isinstance(refs, list) or not refs:
            raise ModelOutputError(f"{difference_id}.evidence_refs 必须是非空数组")
        if not set(refs).issubset(set(candidate["evidence_refs"])):
            raise ModelOutputError(f"{difference_id}.evidence_refs 含未知引用")
        if len(set(refs)) != len(refs):
            raise ModelOutputError(f"{difference_id}.evidence_refs 不能重复")
        evidence = [e for e in hard_facts["evidence"] if e["ref"] in refs]
        if len(evidence) != len(refs):
            raise ModelOutputError(f"{difference_id}.evidence_refs 无法回溯")
        evidence_sources = {e["source_id"] for e in evidence}
        if set(source_refs) != evidence_sources:
            raise ModelOutputError(
                f"{difference_id}.source_refs 必须与所选证据的实际来源一致"
            )
        normalized.append(
            {
                "difference_id": difference_id,
                "title": candidate["title"],
                "focus_key": candidate["focus_key"],
                "focus_label": candidate["focus_label"],
                "metric": candidate["metric"],
                "metric_label": candidate["metric_label"],
                "direction": candidate["direction"],
                "priority": priority_int,
                **fields,
                "source_refs": source_refs,
                "source_details": [s for s in candidate["sources"] if s["id"] in source_refs],
                "lower": candidate["lower"],
                "higher": candidate["higher"],
                "gap": candidate["gap"],
                "evidence": evidence,
            }
        )
    focus = set(hard_facts["user_focus"])
    if not (selected_focus & focus):
        raise ModelOutputError("模型未选择任何覆盖用户关注点的差异")
    normalized.sort(key=lambda item: (-item["priority"], item["difference_id"]))
    output_sha = hashlib.sha256(
        json.dumps(output, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {
        "summary": summary.strip(),
        "items": normalized,
        "selected_count": len(normalized),
        "candidate_count": len(candidates),
        "deferred_differences": sorted(set(candidates) - selected),
        "selected_focus": sorted(selected_focus),
        "output_sha256": output_sha,
    }


def chat_json(messages: list[dict[str, str]], retries: int = 1) -> dict[str, Any]:
    """Send a JSON-mode chat and parse the reply; retries only on transport errors."""
    cfg = _config()
    payload = {
        "model": cfg["model"],
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": messages,
    }
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            response = _post_json(payload, cfg)
            break
        except ModelTransportError as exc:
            last = exc
            if attempt >= retries:
                raise
    else:  # pragma: no cover - loop always breaks or raises
        raise last  # type: ignore[misc]
    raw = _content(response)
    try:
        return json.loads(_strip_fence(raw))
    except json.JSONDecodeError as exc:
        raise ModelOutputError("模型输出不是合法 JSON") from exc


def probe_model() -> dict[str, Any]:
    """One-shot reachability probe for the configured endpoint."""
    reply = chat_json(
        [
            {"role": "system", "content": "只输出 JSON，不要 markdown。"},
            {"role": "user", "content": '返回 {"ok": true} 这个对象。'},
        ]
    )
    return {"ok": True, "reply_keys": sorted(reply) if isinstance(reply, dict) else []}


def request_model_compare(hard_facts: dict[str, Any]) -> dict[str, Any]:
    cfg = _config()
    payload = _request_payload(hard_facts)
    request_sha = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    response = _post_json(payload, cfg)
    raw = _content(response)
    try:
        output = json.loads(_strip_fence(raw))
    except json.JSONDecodeError as exc:
        raise ModelOutputError("模型输出不是合法 JSON") from exc
    validated = validate_model_output(output, hard_facts)
    run = {
        "run_id": str(uuid.uuid4()),
        "provider": "openai-compatible",
        "model": cfg["model"],
        "host": cfg["host"],
        "request_sha256": request_sha,
        "output_sha256": validated["output_sha256"],
        "created_at": now_iso(),
        "temperature": 0,
    }
    return {"model_run": run, "model_output": output, "comparison": validated}


__all__ = [
    "ARTIFACT_KIND",
    "MODEL_TASK",
    "ModelConfigError",
    "ModelOutputError",
    "ModelTransportError",
    "chat_json",
    "model_status",
    "probe_model",
    "request_model_compare",
    "validate_model_output",
]
