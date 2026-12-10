"""Deterministic fund facts, peer ranks and difference candidates for fund_compare."""
from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any

FOCUS_LABELS = {
    "fee": "综合费率",
    "drawdown": "最大回撤",
    "sharpe": "夏普比率",
    "holder_structure": "持有人结构",
    "size": "基金规模",
    "return": "年化收益",
}

FOCUS_ALIASES = {
    "fee": "fee",
    "费率": "fee",
    "综合费率": "fee",
    "成本": "fee",
    "drawdown": "drawdown",
    "回撤": "drawdown",
    "最大回撤": "drawdown",
    "sharpe": "sharpe",
    "夏普": "sharpe",
    "夏普比率": "sharpe",
    "holder_structure": "holder_structure",
    "持有人结构": "holder_structure",
    "机构占比": "holder_structure",
    "size": "size",
    "规模": "size",
    "基金规模": "size",
    "return": "return",
    "收益": "return",
    "年化收益": "return",
}

METRIC_LABELS = {
    "total_fee_rate": "综合费率",
    "max_drawdown": "最大回撤",
    "sharpe_3y": "三年夏普",
    "institutional_ratio": "机构持有人占比",
    "size_cny": "基金规模",
    "annualized_3y_return": "三年年化收益",
}


class FactInputError(ValueError):
    """Raised when fund facts are missing, inconsistent or out of range."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise FactInputError(message)


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise FactInputError(f"{field} 必须是非空字符串")
    return value.strip()


def _number(
    value: Any,
    field: str,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FactInputError(f"{field} 必须是数值")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise FactInputError(f"{field} 必须是有限数值")
    if minimum is not None and number < minimum:
        raise FactInputError(f"{field} 不能小于 {minimum}")
    if maximum is not None and number > maximum:
        raise FactInputError(f"{field} 不能大于 {maximum}")
    return number


def normalize_focus(raw: Any) -> list[str]:
    _require(isinstance(raw, list) and bool(raw), "user_focus 必须是非空数组")
    normalized: list[str] = []
    for index, item in enumerate(raw):
        _require(isinstance(item, str) and bool(item.strip()), f"user_focus[{index}] 无效")
        key = FOCUS_ALIASES.get(item.strip())
        _require(key is not None, f"未知关注点：{item!r}")
        if key not in normalized:
            normalized.append(key)
    _require(1 <= len(normalized) <= 6, "user_focus 至少一项且不能重复超过六项")
    return normalized


def _sources(case: dict[str, Any]) -> list[dict[str, Any]]:
    sources = case.get("sources")
    _require(isinstance(sources, list) and bool(sources), "sources 必须是非空数组")
    normalized = []
    seen: set[str] = set()
    for index, source in enumerate(sources):
        _require(isinstance(source, dict), f"sources[{index}] 必须是对象")
        source_id = _text(source.get("id"), f"sources[{index}].id")
        _require(source_id not in seen, f"来源 id 重复：{source_id}")
        seen.add(source_id)
        normalized.append(
            {
                "id": source_id,
                "name": _text(source.get("name"), f"sources[{index}].name"),
                "version": _text(source.get("version"), f"sources[{index}].version"),
                "note": str(source.get("note", "")).strip(),
            }
        )
    return normalized


def _fee(value: Any, field: str) -> dict[str, float]:
    _require(isinstance(value, dict), f"{field} 必须是对象")
    management = _number(value.get("management"), f"{field}.management", 0, 0.1)
    custody = _number(value.get("custody"), f"{field}.custody", 0, 0.1)
    sales = _number(value.get("sales_service", 0), f"{field}.sales_service", 0, 0.1)
    total = management + custody + sales
    _require(total <= 0.2, f"{field} 合计费率不能超过 20%")
    return {
        "management": round(management, 8),
        "custody": round(custody, 8),
        "sales_service": round(sales, 8),
        "total": round(total, 8),
    }


def _funds(case: dict[str, Any], sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    facts = case["facts"]
    category = _text(facts.get("category"), "facts.category")
    funds = facts.get("funds")
    _require(isinstance(funds, list) and 2 <= len(funds) <= 8, "facts.funds 必须是 2-8 只基金")
    source_ids = {source["id"] for source in sources}
    seen_codes: set[str] = set()
    rows = []
    for index, fund in enumerate(funds):
        _require(isinstance(fund, dict), f"facts.funds[{index}] 必须是对象")
        code = _text(fund.get("code"), f"facts.funds[{index}].code")
        _require(code not in seen_codes, f"基金代码重复：{code}")
        seen_codes.add(code)
        name = _text(fund.get("name"), f"facts.funds[{index}].name")
        fund_category = _text(fund.get("category"), f"facts.funds[{index}].category")
        _require(
            fund_category == category,
            f"{code} 的 category 与 facts.category 不一致，不能做同类对照",
        )
        source_id = _text(fund.get("source_id"), f"facts.funds[{index}].source_id")
        _require(source_id in source_ids, f"{code} 的 source_id 不在 sources 中")
        fee = _fee(fund.get("fee"), f"facts.funds[{index}].fee")
        returns = fund.get("returns")
        risk = fund.get("risk")
        holders = fund.get("holders")
        _require(isinstance(returns, dict), f"{code}.returns 必须是对象")
        _require(isinstance(risk, dict), f"{code}.risk 必须是对象")
        _require(isinstance(holders, dict), f"{code}.holders 必须是对象")
        annualized = _number(
            returns.get("annualized_3y"), f"{code}.returns.annualized_3y", -1, 3
        )
        drawdown = _number(risk.get("max_drawdown"), f"{code}.risk.max_drawdown", 0, 1)
        sharpe = _number(risk.get("sharpe_3y"), f"{code}.risk.sharpe_3y", -5, 10)
        institutional = _number(
            holders.get("institutional_ratio"), f"{code}.holders.institutional_ratio", 0, 1
        )
        individual = _number(
            holders.get("individual_ratio"), f"{code}.holders.individual_ratio", 0, 1
        )
        _require(
            abs(institutional + individual - 1) <= 0.02,
            f"{code} 的机构与个人持有人占比之和必须接近 100%",
        )
        size = _number(fund.get("size_cny"), f"{code}.size_cny", 1_000_000, 10_000_000_000_000)
        rows.append(
            {
                "code": code,
                "name": name,
                "category": fund_category,
                "source_id": source_id,
                "fee": fee,
                "total_fee_rate": fee["total"],
                "total_fee_bp": round(fee["total"] * 10000, 2),
                "annualized_3y_return": round(annualized, 8),
                "max_drawdown": round(drawdown, 8),
                "sharpe_3y": round(sharpe, 8),
                "institutional_ratio": round(institutional, 8),
                "individual_ratio": round(individual, 8),
                "size_cny": round(size, 2),
                "size_yi": round(size / 100_000_000, 4),
            }
        )
    return rows


def _rank(rows: list[dict[str, Any]], metric: str, reverse: bool) -> list[dict[str, Any]]:
    ordered = sorted(
        rows, key=lambda row: ((-row[metric]) if reverse else row[metric], row["code"])
    )
    return [
        {"fund_code": row["code"], "fund_name": row["name"], "value": row[metric], "rank": index}
        for index, row in enumerate(ordered, start=1)
    ]


def _pct(value: float, digits: int = 2) -> str:
    return f"{value * 100:.{digits}f}%"


def _display(metric: str, value: float) -> str:
    if metric == "total_fee_rate":
        return f"{_pct(value)}（{value * 10000:.0f}bp）"
    if metric in {"max_drawdown", "institutional_ratio", "annualized_3y_return"}:
        return _pct(value)
    if metric == "size_cny":
        return f"{value / 100_000_000:.2f}亿元"
    return f"{value:.2f}"


def _unit(metric: str) -> str:
    if metric == "total_fee_rate":
        return "ratio"
    if metric in {"max_drawdown", "institutional_ratio", "annualized_3y_return"}:
        return "ratio"
    if metric == "size_cny":
        return "CNY"
    return "score"


def _gap_display(metric: str, gap: float) -> str:
    if metric == "total_fee_rate":
        return f"{gap * 10000:.0f}bp（{gap * 100:.2f}个百分点）"
    if metric == "max_drawdown":
        return f"{gap * 100:.2f}个百分点"
    if metric == "institutional_ratio":
        return f"{gap * 100:.2f}个百分点"
    if metric == "annualized_3y_return":
        return f"{gap * 100:.2f}个百分点"
    if metric == "size_cny":
        return f"{gap / 100_000_000:.2f}亿元"
    return f"{gap:.2f}"


def _evidence(
    rows: list[dict[str, Any]], source_map: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    metrics = (
        ("total_fee_rate", "综合费率"),
        ("max_drawdown", "最大回撤"),
        ("sharpe_3y", "三年夏普"),
        ("institutional_ratio", "机构持有人占比"),
        ("size_cny", "基金规模"),
        ("annualized_3y_return", "三年年化收益"),
    )
    evidence = []
    for metric, label in metrics:
        for row in rows:
            source = source_map[row["source_id"]]
            evidence.append(
                {
                    "ref": f"E:{metric}:{row['code']}",
                    "fund_code": row["code"],
                    "fund_name": row["name"],
                    "metric": metric,
                    "label": label,
                    "value": row[metric],
                    "display": _display(metric, row[metric]),
                    "unit": _unit(metric),
                    "source_id": source["id"],
                    "source_name": source["name"],
                    "source_version": source["version"],
                }
            )
    return evidence


def _details(metric: str, row: dict[str, Any]) -> dict[str, Any]:
    if metric == "total_fee_rate":
        return {
            "management": row["fee"]["management"],
            "custody": row["fee"]["custody"],
            "sales_service": row["fee"]["sales_service"],
            "total": row["fee"]["total"],
        }
    if metric == "institutional_ratio":
        return {
            "institutional_ratio": row["institutional_ratio"],
            "individual_ratio": row["individual_ratio"],
        }
    if metric == "size_cny":
        return {"size_cny": row["size_cny"], "size_yi": row["size_yi"]}
    return {}


def _candidate(
    rows: list[dict[str, Any]],
    metric: str,
    difference_id: str,
    focus_key: str,
    title: str,
    direction: str,
    rank_maps: dict[str, dict[str, int]],
    evidence_refs: set[str],
    source_map: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    lower = min(rows, key=lambda row: (row[metric], row["code"]))
    higher = max(rows, key=lambda row: (row[metric], row["code"]))
    gap = higher[metric] - lower[metric]
    if abs(gap) < 1e-9:
        return None
    endpoints = []
    for row in (lower, higher):
        endpoints.append(
            {
                "fund_code": row["code"],
                "fund_name": row["name"],
                "value": row[metric],
                "display": _display(metric, row[metric]),
                "rank": rank_maps[metric][row["code"]],
                "details": _details(metric, row),
                "source_id": row["source_id"],
            }
        )
    refs = [f"E:{metric}:{lower['code']}", f"E:{metric}:{higher['code']}"]
    for ref in refs:
        if ref not in evidence_refs:
            raise FactInputError(f"候选证据缺失：{ref}")
    source_ids = sorted({lower["source_id"], higher["source_id"]})
    return {
        "difference_id": difference_id,
        "focus_key": focus_key,
        "focus_label": FOCUS_LABELS[focus_key],
        "title": title,
        "metric": metric,
        "metric_label": METRIC_LABELS[metric],
        "direction": direction,
        "lower": endpoints[0],
        "higher": endpoints[1],
        "gap": {
            "value": round(abs(gap), 8),
            "display": _gap_display(metric, abs(gap)),
            "unit": _unit(metric),
        },
        "evidence_refs": refs,
        "source_ids": source_ids,
        "sources": [source_map[source_id] for source_id in source_ids],
    }


def compute_hard_facts(case: dict[str, Any]) -> dict[str, Any]:
    _require(isinstance(case.get("facts"), dict) and case["facts"], "facts 必须是非空对象")
    facts = case["facts"]
    category = _text(facts.get("category"), "facts.category")
    as_of = _text(facts.get("as_of"), "facts.as_of")
    try:
        date.fromisoformat(as_of)
    except ValueError as exc:
        raise FactInputError("facts.as_of 必须是 YYYY-MM-DD") from exc
    currency = _text(facts.get("currency", "CNY"), "facts.currency").upper()
    focus = normalize_focus(case.get("user_focus"))
    sources = _sources(case)
    source_map = {source["id"]: source for source in sources}
    rows = _funds(case, sources)
    evidence = _evidence(rows, source_map)
    evidence_refs = {item["ref"] for item in evidence}
    ranks = {
        "total_fee_rate": _rank(rows, "total_fee_rate", reverse=False),
        "max_drawdown": _rank(rows, "max_drawdown", reverse=False),
        "sharpe_3y": _rank(rows, "sharpe_3y", reverse=True),
        "institutional_ratio": _rank(rows, "institutional_ratio", reverse=True),
        "size_cny": _rank(rows, "size_cny", reverse=True),
        "annualized_3y_return": _rank(rows, "annualized_3y_return", reverse=True),
    }
    rank_maps = {
        metric: {item["fund_code"]: item["rank"] for item in items}
        for metric, items in ranks.items()
    }
    specs = (
        ("total_fee_rate", "DIFF_FEE", "fee", "综合费率差异", "lower_better"),
        ("max_drawdown", "DIFF_DRAWDOWN", "drawdown", "最大回撤差异", "lower_better"),
        ("sharpe_3y", "DIFF_SHARPE", "sharpe", "夏普比率差异", "higher_better"),
        (
            "institutional_ratio",
            "DIFF_HOLDER",
            "holder_structure",
            "机构持有人占比差异",
            "neutral",
        ),
        ("size_cny", "DIFF_SIZE", "size", "基金规模差异", "neutral"),
        (
            "annualized_3y_return",
            "DIFF_RETURN",
            "return",
            "三年年化收益差异",
            "higher_better",
        ),
    )
    candidates = []
    for metric, difference_id, focus_key, title, direction in specs:
        candidate = _candidate(
            rows,
            metric,
            difference_id,
            focus_key,
            title,
            direction,
            rank_maps,
            evidence_refs,
            source_map,
        )
        if candidate is not None:
            candidates.append(candidate)
    payload = {
        "schema": "fund_compare.hard_facts.v1",
        "case_id": _text(case.get("case_id"), "case_id"),
        "category": category,
        "as_of": as_of,
        "currency": currency,
        "user_focus": focus,
        "focus_points": [{"key": key, "label": FOCUS_LABELS[key]} for key in focus],
        "fund_count": len(rows),
        "funds": rows,
        "ranks": ranks,
        "candidates": candidates,
        "candidate_count": len(candidates),
        "evidence": evidence,
        "evidence_count": len(evidence),
        "sources": sources,
    }
    payload["hard_facts_sha256"] = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    return payload


def allowed_numbers(hard_facts: dict[str, Any]) -> set[float]:
    values: set[float] = {
        float(hard_facts["fund_count"]),
        float(hard_facts["candidate_count"]),
        float(hard_facts["evidence_count"]),
    }
    for token in hard_facts["as_of"].replace("-", " ").split():
        try:
            values.add(float(token))
        except ValueError:
            pass
    for fund in hard_facts["funds"]:
        for key in (
            "total_fee_rate",
            "total_fee_bp",
            "annualized_3y_return",
            "max_drawdown",
            "sharpe_3y",
            "institutional_ratio",
            "individual_ratio",
            "size_yi",
        ):
            value = float(fund[key])
            values.add(round(value, 3))
            if key in {
                "total_fee_rate",
                "annualized_3y_return",
                "max_drawdown",
                "institutional_ratio",
                "individual_ratio",
            }:
                values.add(round(value * 100, 2))
        for fee_value in fund["fee"].values():
            values.add(round(float(fee_value), 3))
    for candidate in hard_facts["candidates"]:
        values.add(round(float(candidate["gap"]["value"]), 3))
        if candidate["metric"] == "total_fee_rate":
            values.add(round(float(candidate["gap"]["value"]) * 10000, 2))
            values.add(round(float(candidate["gap"]["value"]) * 100, 2))
        elif candidate["metric"] in {
            "max_drawdown",
            "institutional_ratio",
            "annualized_3y_return",
        }:
            values.add(round(float(candidate["gap"]["value"]) * 100, 2))
        elif candidate["metric"] == "size_cny":
            values.add(round(float(candidate["gap"]["value"]) / 100_000_000, 2))
    return values


__all__ = [
    "FOCUS_LABELS",
    "FactInputError",
    "allowed_numbers",
    "compute_hard_facts",
    "normalize_focus",
]
