"""Read-only business tools exposed to the runtime model during comparison."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

TOOL_VERSION = "1.0"
TOOL_STEP_LIMIT = 5
PRIORITY_WEIGHTS = {"高": 3, "中": 2, "低": 1}

FOCUS_LABELS = {
    "fee": "费率敏感",
    "drawdown": "回撤承受",
    "sharpe": "风险收益",
    "holder_structure": "持有人结构",
    "size": "规模",
    "return": "历史收益",
}


class ToolError(Exception):
    """Raised when a tool call is unknown or its arguments are invalid."""

    def __init__(self, code: str, message: str, available: list[str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.available = available or []


def _spec(name: str, params: tuple[str, ...], min_args: int = 0) -> dict[str, Any]:
    return {"name": name, "params": list(params), "min_args": min_args}


SPECS: tuple[dict[str, Any], ...] = (
    _spec("case_profile", ()),
    _spec("fund_profile", ("code",)),
    _spec("metric_compare", ("metric",)),
    _spec("difference_detail", ("difference_id",)),
    _spec("evidence_lookup", ("ref",)),
)

METRICS = {
    "total_fee_rate": "综合费率",
    "max_drawdown": "最大回撤",
    "sharpe_3y": "三年夏普",
    "institutional_ratio": "机构持有人占比",
    "size_cny": "基金规模",
    "annualized_3y_return": "三年年化收益",
}


@dataclass
class ToolRegistry:
    hard_facts: dict[str, Any]

    def names(self) -> list[str]:
        return [spec["name"] for spec in SPECS]

    def specs(self) -> list[dict[str, Any]]:
        return [dict(spec) for spec in SPECS]

    def call(self, name: Any, args: Any) -> dict[str, Any]:
        if not isinstance(name, str) or name not in self.names():
            raise ToolError(
                "unknown_tool",
                f"未注册的工具: {name!r}",
                available=self.names(),
            )
        if not isinstance(args, dict):
            raise ToolError("bad_args", "args 必须是 JSON 对象")
        spec = next(item for item in SPECS if item["name"] == name)
        allowed = set(spec["params"])
        extra = set(args) - allowed
        if extra:
            raise ToolError("bad_args", f"{name} 不接受参数: {sorted(extra)}")
        if len(args) < spec["min_args"]:
            raise ToolError("bad_args", f"{name} 缺少参数: {spec['params']}")
        for key, value in args.items():
            if not isinstance(value, str) or not value.strip():
                raise ToolError("bad_args", f"{name}.{key} 必须是非空字符串")
        handler: Callable[[dict[str, Any]], dict[str, Any]] = getattr(self, f"_{name}")
        try:
            return handler(args)
        except KeyError as exc:
            raise ToolError("not_found", f"{name} 未找到对象: {exc}") from exc

    def _case_profile(self, _: dict[str, Any]) -> dict[str, Any]:
        facts = self.hard_facts
        return {
            "case_id": facts["case_id"],
            "category": facts["category"],
            "as_of": facts["as_of"],
            "user_focus": facts["user_focus"],
            "focus_points": facts["focus_points"],
            "fund_count": facts["fund_count"],
            "funds": [
                {"code": fund["code"], "name": fund["name"]} for fund in facts["funds"]
            ],
            "candidate_ids": [item["difference_id"] for item in facts["candidates"]],
            "candidate_count": facts["candidate_count"],
            "evidence_count": facts["evidence_count"],
            "metrics": METRICS,
        }

    def _fund_profile(self, args: dict[str, Any]) -> dict[str, Any]:
        code = args["code"]
        fund = next(item for item in self.hard_facts["funds"] if item["code"] == code)
        ranks = {
            metric: next(
                (
                    item["rank"]
                    for item in self.hard_facts["ranks"][metric]
                    if item["fund_code"] == code
                ),
                None,
            )
            for metric in METRICS
        }
        return {"fund": fund, "ranks": ranks}

    def _metric_compare(self, args: dict[str, Any]) -> dict[str, Any]:
        metric = args["metric"]
        if metric not in METRICS:
            raise ToolError(
                "bad_args", f"未知指标 {metric}", available=sorted(METRICS)
            )
        ranking = self.hard_facts["ranks"][metric]
        funds = {fund["code"]: fund for fund in self.hard_facts["funds"]}
        rows = []
        for item in ranking:
            fund = funds[item["fund_code"]]
            rows.append(
                {
                    "rank": item["rank"],
                    "fund_code": item["fund_code"],
                    "fund_name": item["fund_name"],
                    "value": fund[metric],
                    "source_id": fund["source_id"],
                }
            )
        return {"metric": metric, "metric_label": METRICS[metric], "rows": rows}

    def _difference_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        difference_id = args["difference_id"]
        candidate = next(
            item
            for item in self.hard_facts["candidates"]
            if item["difference_id"] == difference_id
        )
        evidence = [
            item for item in self.hard_facts["evidence"]
            if item["ref"] in candidate["evidence_refs"]
        ]
        return {"candidate": candidate, "evidence": evidence}

    def _evidence_lookup(self, args: dict[str, Any]) -> dict[str, Any]:
        ref = args["ref"]
        item = next(
            (row for row in self.hard_facts["evidence"] if row["ref"] == ref), None
        )
        if item is None:
            raise ToolError(
                "not_found",
                f"未找到证据 {ref}",
                available=[row["ref"] for row in self.hard_facts["evidence"]],
            )
        return {"evidence": item}


def build_registry(hard_facts: dict[str, Any]) -> ToolRegistry:
    return ToolRegistry(hard_facts)


__all__ = [
    "TOOL_STEP_LIMIT",
    "TOOL_VERSION",
    "ToolError",
    "ToolRegistry",
    "build_registry",
]
