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


ADVICE_WORDS = (
    "买入",
    "卖出",
    "加仓",
    "减仓",
    "评级",
    "目标价",
    "目标收益",
    "推荐",
    "建议申购",
    "建议赎回",
)

NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?")
DATE_RE = re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}")
METRIC_LABELS = {
    "total_fee_rate": ("综合费率", "费率", "管理费率", "托管费率", "销售服务费率", "费用"),
    "max_drawdown": ("最大回撤", "回撤"),
    "sharpe_3y": ("三年夏普", "夏普", "夏普比率"),
    "institutional_ratio": ("机构持有人占比", "机构占比", "持有人结构", "机构持有"),
    "size_cny": ("基金规模", "规模", "资产规模"),
    "annualized_3y_return": ("三年年化收益", "年化收益", "收益率", "收益"),
}
COUNT_LABELS = ("基金数量", "候选差异", "证据数量", "基金", "候选", "证据")
ALL_LABEL_RULES = tuple(
    (metric, label)
    for metric, labels in METRIC_LABELS.items()
    for label in labels
) + tuple((None, label) for label in COUNT_LABELS)


def _fund_atoms(
    hard_facts: dict[str, Any], candidate: dict[str, Any] | None
) -> list[dict[str, Any]]:
    atoms: list[dict[str, Any]] = []
    funds = hard_facts["funds"]
    codes = {fund["code"] for fund in funds}
    if candidate is not None:
        codes = {candidate["lower"]["fund_code"], candidate["higher"]["fund_code"]}
    metrics = (
        ("total_fee_rate", "ratio"),
        ("max_drawdown", "ratio"),
        ("sharpe_3y", "score"),
        ("institutional_ratio", "ratio"),
        ("size_cny", "cny"),
        ("annualized_3y_return", "ratio"),
    )

    def add(
        label: str,
        metric: str,
        value: float,
        unit: str,
        fund: dict[str, Any],
        kind: str,
    ) -> None:
        atoms.append(
            {
                "label": label,
                "metric": metric,
                "unit": unit,
                "kind": kind,
                "funds": {fund["code"], fund["name"], fund["source_id"]},
                "values": {
                    "raw": float(value),
                    "pct": float(value) * 100,
                    "bp": float(value) * 10000,
                    "yi": float(value) / 100_000_000,
                },
            }
        )

    for fund in funds:
        if fund["code"] not in codes:
            continue
        for metric_key, unit in metrics:
            add(metric_key, metric_key, float(fund[metric_key]), unit, fund, "metric")
        for key in ("management", "custody", "sales_service", "total"):
            add(
                "total_fee_rate",
                "total_fee_rate",
                float(fund["fee"][key]),
                "ratio",
                fund,
                "fee_detail",
            )
        add(
            "institutional_ratio",
            "institutional_ratio",
            float(fund["individual_ratio"]),
            "ratio",
            fund,
            "holder_individual",
        )
    if candidate is not None:
        for endpoint in (candidate["lower"], candidate["higher"]):
            add(
                candidate["metric"],
                candidate["metric"],
                float(endpoint["value"]),
                candidate["gap"]["unit"],
                {"code": endpoint["fund_code"], "name": endpoint["fund_name"], "source_id": ""},
                "candidate_endpoint",
            )
        add(
            candidate["metric"],
            candidate["metric"],
            float(candidate["gap"]["value"]),
            candidate["gap"]["unit"],
            {"code": "", "name": "", "source_id": ""},
            "candidate_gap",
        )
    else:
        for item in hard_facts["candidates"]:
            add(
                item["metric"],
                item["metric"],
                float(item["gap"]["value"]),
                item["gap"]["unit"],
                {
                    "code": "",
                    "name": "",
                    "source_id": "",
                },
                "candidate_gap",
            )
    for count, label in (
        (hard_facts["fund_count"], "基金数量"),
        (hard_facts["candidate_count"], "候选差异"),
        (hard_facts["evidence_count"], "证据数量"),
    ):
        atoms.append(
            {
                "label": "count",
                "metric": "count",
                "unit": "count",
                "kind": "count",
                "funds": set(),
                "values": {"raw": float(count), "pct": 0.0, "bp": 0.0, "yi": 0.0},
                "count_label": label,
            }
        )
    return atoms


def _fact_dates(hard_facts: dict[str, Any]) -> set[str]:
    dates = {hard_facts["as_of"]}
    for source in hard_facts["sources"]:
        version = source["version"]
        if DATE_RE.fullmatch(version):
            dates.add(version)
    return dates


def _unit_near(text: str, end: int) -> str:
    suffix = text[end: end + 14]
    if "bp" in suffix or "基点" in suffix:
        return "bp"
    if "%" in suffix or "％" in suffix or "百分之" in suffix:
        return "pct"
    if "个百分点" in suffix:
        return "point"
    if "亿" in suffix:
        return "yi"
    return "raw"


def _is_operational_number(text: str, end: int) -> bool:
    suffix = text[end: end + 10].lstrip()
    return suffix.startswith(
        (
            "年",
            "天",
            "日",
            "月",
            "周",
            "小时",
            "分钟",
            "秒",
            "次",
            "步",
            "个交易日",
            "交易日",
            "季度",
        )
    )


def _value_allowed(token: float, atom: dict[str, Any], unit: str) -> bool:
    key = "pct" if unit == "point" else unit
    value = float(atom["values"].get(key, atom["values"]["raw"]))
    tolerance = max(0.006, abs(value) * 0.0005)
    return abs(token - value) <= tolerance


def _alias_gap(text: str, start: int, end: int, alias: str) -> int | None:
    left = max(0, start - 55)
    right = min(len(text), end + 55)
    pos = text.find(alias, left, right)
    best: int | None = None
    while pos != -1:
        alias_end = pos + len(alias)
        if alias_end <= start:
            gap = start - alias_end
        elif pos >= end:
            gap = pos - end
        else:
            gap = 0
        best = gap if best is None else min(best, gap)
        if best == 0:
            break
        pos = text.find(alias, pos + 1, right)
    return best


def _nearest_labels(text: str, start: int, end: int) -> tuple[set[str], set[str]]:
    metric_gap: int | None = None
    metric_keys: set[str] = set()
    count_gap: int | None = None
    count_labels: set[str] = set()
    for metric, label in ALL_LABEL_RULES:
        gap = _alias_gap(text, start, end, label)
        if gap is None:
            continue
        if metric is None:
            if count_gap is None or gap < count_gap:
                count_gap = gap
                count_labels = {label}
            elif gap == count_gap:
                count_labels.add(label)
        else:
            if metric_gap is None or gap < metric_gap:
                metric_gap = gap
                metric_keys = {metric}
            elif gap == metric_gap:
                metric_keys.add(metric)
    if metric_gap is not None and (count_gap is None or metric_gap <= count_gap):
        return metric_keys, set()
    if count_gap is not None:
        return set(), count_labels
    return set(), set()


def _nearest_fund_codes(
    text: str, start: int, end: int, hard_facts: dict[str, Any]
) -> set[str]:
    left = max(0, start - 55)
    right = min(len(text), end + 55)
    before: dict[str, int] = {}
    after: dict[str, int] = {}
    for fund in hard_facts["funds"]:
        for mention in {fund["code"], fund["name"]}:
            if not mention:
                continue
            pos = text.find(mention, left, right)
            while pos != -1:
                mention_end = pos + len(mention)
                if mention_end <= start:
                    gap = start - mention_end
                    before[fund["code"]] = min(before.get(fund["code"], 10**9), gap)
                elif pos >= end:
                    gap = pos - end
                    after[fund["code"]] = min(after.get(fund["code"], 10**9), gap)
                else:
                    before[fund["code"]] = 0
                pos = text.find(mention, pos + 1, right)
    if before:
        gap = min(before.values())
        return {code for code, item_gap in before.items() if item_gap == gap}
    if after:
        gap = min(after.values())
        return {code for code, item_gap in after.items() if item_gap == gap}
    return set()


def _guard_text(
    text: Any,
    field: str,
    hard_facts: dict[str, Any],
    candidate: dict[str, Any] | None = None,
) -> None:
    if not isinstance(text, str):
        return
    advice = [word for word in ADVICE_WORDS if word in text]
    if advice:
        raise ModelOutputError(f"{field} 含投资建议措辞: {','.join(advice)}")
    date_spans: list[tuple[int, int]] = []
    for match in DATE_RE.finditer(text):
        value = match.group(0)
        if value not in _fact_dates(hard_facts):
            raise ModelOutputError(f"{field} 含未经硬事实支持的日期: {value}")
        date_spans.append((match.start(), match.end()))
    atoms = _fund_atoms(hard_facts, candidate)
    for match in NUMBER_RE.finditer(text):
        if any(start <= match.start() < end for start, end in date_spans):
            continue
        token = match.group(0)
        value = float(token)
        if token.isdigit() and 1900 <= int(token) <= 2100:
            continue
        if _is_operational_number(text, match.end()):
            continue
        metric_keys, count_labels = _nearest_labels(text, match.start(), match.end())
        unit = _unit_near(text, match.end())
        if not metric_keys and not count_labels:
            if unit in {"pct", "bp", "point", "yi"}:
                raise ModelOutputError(f"{field} 的数字未绑定指标、基金、单位或来源: {token}")
            continue
        if metric_keys:
            allowed = [
                atom
                for atom in atoms
                if atom["kind"] != "count" and atom["metric"] in metric_keys
            ]
        else:
            allowed = [atom for atom in atoms if atom["kind"] == "count"]
        if candidate is not None:
            allowed = [
                atom
                for atom in allowed
                if atom["kind"] == "count" or atom["metric"] == candidate["metric"]
            ]
        codes = _nearest_fund_codes(text, match.start(), match.end(), hard_facts)
        if codes:
            allowed = [atom for atom in allowed if atom["funds"] & codes]
        if not allowed:
            raise ModelOutputError(f"{field} 的声明未绑定到候选差异的指标、基金与来源: {token}")
        if not any(_value_allowed(value, atom, unit) for atom in allowed):
            raise ModelOutputError(f"{field} 含未经硬事实支持的数字: {token}")


def _guard_source_note(text: str, field: str, candidate: dict[str, Any]) -> None:
    source_ids = {source["id"] for source in candidate["sources"]}
    source_names: set[str] = set()
    for source in candidate["sources"]:
        name = source["name"]
        source_names.add(name)
        source_names.add(name.split("（")[0].strip())
        source_names.add(name.replace("合成基金", "").split("（")[0].strip())
    if any(source_id in text for source_id in source_ids):
        return
    if any(name and name in text for name in source_names):
        return
    raise ModelOutputError(f"{field} 必须说明候选差异的真实来源")


def validate_text_guard(
    text: Any,
    field: str,
    hard_facts: dict[str, Any],
    candidate: dict[str, Any] | None = None,
) -> None:
    """Public wrapper used by the plan validator for model-authored text."""
    _guard_text(text, field, hard_facts, candidate)


def validate_model_output(output: Any, hard_facts: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(output, dict):
        raise ModelOutputError("模型输出根必须是 JSON 对象")
    summary = output.get("summary")
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 600:
        raise ModelOutputError("summary 必须是非空字符串且不超过 600 字")
    _guard_text(summary, "summary", hard_facts)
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
            _guard_text(fields[field], f"{difference_id}.{field}", hard_facts, candidate)
            if field == "source_note":
                _guard_source_note(fields[field], f"{difference_id}.{field}", candidate)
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
                "fact_binding": {
                    "metric": candidate["metric"],
                    "metric_label": candidate["metric_label"],
                    "unit": candidate["gap"]["unit"],
                    "lower_fund": candidate["lower"]["fund_code"],
                    "higher_fund": candidate["higher"]["fund_code"],
                    "source_ids": candidate["source_ids"],
                },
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
    "validate_text_guard",
]
