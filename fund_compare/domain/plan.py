"""Multi-step planning loop: model chooses tools, observes results, then produces the card."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from fund_compare.domain.model import (
    ModelOutputError,
    validate_model_output,
    validate_text_guard,
)
from fund_compare.domain.tools import (
    TOOL_STEP_LIMIT,
    TOOL_VERSION,
    ToolError,
    ToolRegistry,
)

ChatFn = Callable[[list[dict[str, str]]], dict[str, Any]]


class PlanError(ModelOutputError):
    """Raised when the plan violates the tool/step protocol or final-output guards."""


class PlanStepLimitError(PlanError):
    """Raised when the model does not converge within the step budget."""


def _json_digest(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


SYSTEM_PROMPT = (
    "你是同类基金差异对照助手，不做选基推荐或收益承诺。"
    "每轮只输出一个 JSON 对象："
    '{"action":"tool","tool":"工具名","args":{...},"reason":"为什么查它"} '
    '或 {"action":"final","summary":...,"items":[...],"explanations":[...],"narrative":"..."}。'
    "先查工具再出结论；final 之前必须至少成功调用一次工具。"
    "硬规则已算好费率、回撤、夏普、占比、规模、收益与同类排名；"
    "只能从候选差异中选择，不得新增差异，也不得改写任何数字。"
    "items 每项含 difference_id、priority(1-5 整数)、why_it_matters、tradeoff、"
    "source_note、source_refs、evidence_refs；explanations 与所选差异一一对应，"
    "含 why(20-240字) 与 uncertainty(8-200字)；narrative 200-1200 字，"
    "逐条提到所选 difference_id，不得出现买入/卖出/加仓/减仓/评级/目标收益等表述。"
)


def _user_prompt(hard_facts: dict[str, Any], registry: ToolRegistry) -> str:
    outline = {
        "task": "结合用户关注点选择同类基金差异并解释来源",
        "case_id": hard_facts["case_id"],
        "category": hard_facts["category"],
        "as_of": hard_facts["as_of"],
        "user_focus": hard_facts["user_focus"],
        "funds": [
            {"code": fund["code"], "name": fund["name"]} for fund in hard_facts["funds"]
        ],
        "candidate_ids": [item["difference_id"] for item in hard_facts["candidates"]],
        "tools": registry.specs(),
        "max_steps": TOOL_STEP_LIMIT,
    }
    return json.dumps(outline, ensure_ascii=False, sort_keys=True)


def run_plan(
    hard_facts: dict[str, Any],
    registry: ToolRegistry,
    chat: ChatFn,
    max_steps: int = TOOL_STEP_LIMIT,
) -> dict[str, Any]:
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": _user_prompt(hard_facts, registry)},
    ]
    trace: list[dict[str, Any]] = []
    successful_tools = 0
    failed_tools = 0
    for step in range(1, max_steps + 1):
        reply = chat(messages)
        if not isinstance(reply, dict):
            raise PlanError("模型每轮必须返回 JSON 对象")
        action = reply.get("action")
        if action == "tool":
            tool = reply.get("tool")
            args = reply.get("args")
            reason = reply.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise PlanError("工具调用必须写明 reason")
            try:
                data = registry.call(tool, {} if args is None else args)
                ok = True
                observation = {"ok": True, "data": data}
            except ToolError as exc:
                ok = False
                observation = {
                    "ok": False,
                    "error": {
                        "code": exc.code,
                        "message": exc.message,
                        "available": exc.available,
                    },
                }
            if ok:
                successful_tools += 1
            else:
                failed_tools += 1
            trace.append(
                {
                    "step": step,
                    "action": "tool",
                    "tool": tool,
                    "args": args if isinstance(args, dict) else {},
                    "reason": reason.strip(),
                    "ok": ok,
                    "observation": observation,
                    "observation_sha256": _json_digest(observation),
                }
            )
            messages.append(
                {
                    "role": "assistant",
                    "content": json.dumps(reply, ensure_ascii=False, sort_keys=True),
                }
            )
            messages.append(
                {
                    "role": "user",
                    "content": "工具返回：" + json.dumps(observation, ensure_ascii=False),
                }
            )
            continue
        if action == "final":
            if successful_tools < 1:
                raise PlanError("final 之前必须先成功调用至少一次业务工具")
            payload = {key: reply.get(key) for key in ("summary", "items")}
            review = validate_model_output(payload, hard_facts)
            selected = [item["difference_id"] for item in review["items"]]
            explanations = validate_explanations(
                reply.get("explanations"), selected, hard_facts
            )
            narrative = validate_narrative(reply.get("narrative"), selected, hard_facts)
            trace.append(
                {
                    "step": step,
                    "action": "final",
                    "reason": str(reply.get("reason", "")).strip(),
                    "ok": True,
                    "args": {},
                    "observation": {"ok": True, "selected": selected},
                    "observation_sha256": _json_digest({"ok": True, "selected": selected}),
                }
            )
            plan = {
                "tool_version": TOOL_VERSION,
                "max_steps": max_steps,
                "step_count": step,
                "tool_call_count": successful_tools + failed_tools,
                "failed_tool_count": failed_tools,
                "stop_reason": "final",
                "trace": trace,
            }
            plan["plan_sha256"] = _json_digest(trace)
            return {
                "review": review,
                "explanations": explanations,
                "narrative": narrative,
                "raw_output": {**reply, "action": "final"},
                "plan": plan,
            }
        raise PlanError("action 只能是 tool 或 final")
    raise PlanStepLimitError(f"模型在 {max_steps} 步内未收敛，最后一步仍为工具调用")


def validate_explanations(
    raw: Any,
    selected: list[str],
    hard_facts: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        raise PlanError("explanations 必须是数组")
    seen: list[str] = []
    normalized: list[dict[str, str]] = []
    candidates = {
        item["difference_id"]: item for item in (hard_facts or {}).get("candidates", [])
    }
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise PlanError(f"explanations[{index}] 必须是对象")
        difference_id = item.get("difference_id")
        if not isinstance(difference_id, str) or difference_id not in selected:
            raise PlanError(f"explanations[{index}] 的 difference_id 不在所选差异中")
        if difference_id in seen:
            raise PlanError(f"explanations 重复: {difference_id}")
        seen.append(difference_id)
        why = item.get("why")
        if not isinstance(why, str) or not (20 <= len(why.strip()) <= 240):
            raise PlanError(f"{difference_id}.why 必须是 20-240 字")
        uncertainty = item.get("uncertainty")
        if not isinstance(uncertainty, str) or not (8 <= len(uncertainty.strip()) <= 200):
            raise PlanError(f"{difference_id}.uncertainty 必须是 8-200 字")
        if hard_facts is not None:
            candidate = candidates.get(difference_id)
            if candidate is None:
                raise PlanError(f"{difference_id} 不在候选差异中")
            try:
                validate_text_guard(why, f"{difference_id}.why", hard_facts, candidate)
                validate_text_guard(
                    uncertainty, f"{difference_id}.uncertainty", hard_facts, candidate
                )
            except ModelOutputError as exc:
                raise PlanError(str(exc)) from exc
        normalized.append(
            {
                "difference_id": difference_id,
                "why": why.strip(),
                "uncertainty": uncertainty.strip(),
            }
        )
    if sorted(seen) != sorted(selected):
        raise PlanError("explanations 必须与所选差异一一对应")
    return normalized


FORBIDDEN_WORDS = ("买入", "卖出", "加仓", "减仓", "评级", "目标价", "目标收益", "推荐")


def validate_narrative(
    raw: Any, selected: list[str], hard_facts: dict[str, Any] | None = None
) -> str:
    if not isinstance(raw, str) or not (200 <= len(raw.strip()) <= 1200):
        raise PlanError("narrative 必须是 200-1200 字")
    text = raw.strip()
    for difference_id in selected:
        if difference_id not in text:
            raise PlanError(f"narrative 未提到所选差异 {difference_id}")
    for word in FORBIDDEN_WORDS:
        if word in text:
            raise PlanError(f"narrative 含有不建议出现的表述: {word}")
    if hard_facts is not None:
        try:
            validate_text_guard(text, "narrative", hard_facts)
        except ModelOutputError as exc:
            raise PlanError(str(exc)) from exc
    return text


def validate_plan(
    plan: Any,
    registry: ToolRegistry,
    selected: list[str],
    hard_facts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Replay every recorded tool call and reconcile all plan counters."""
    if not isinstance(plan, dict):
        raise PlanError("plan 必须是对象")
    trace = plan.get("trace")
    if not isinstance(trace, list) or not trace:
        raise PlanError("plan.trace 必须是非空数组")
    _require(plan.get("tool_version") == TOOL_VERSION, "plan.tool_version 与当前工具版本不一致")
    _require(plan.get("max_steps") == TOOL_STEP_LIMIT, "plan.max_steps 与工具步数上限不一致")
    _require(plan.get("stop_reason") == "final", "plan.stop_reason 必须是 final")
    _require(plan.get("step_count") == len(trace), "plan.step_count 与 trace 不一致")
    _require(len(trace) <= TOOL_STEP_LIMIT, "plan.trace 实际步数超过工具步数上限")
    _require(plan.get("plan_sha256") == _json_digest(trace), "plan 摘要与 trace 不一致")

    tool_steps: list[dict[str, Any]] = []
    final_steps = 0
    for index, step in enumerate(trace, start=1):
        _require(isinstance(step, dict), f"plan.trace[{index - 1}] 必须是对象")
        _require(step.get("step") == index, f"plan.trace 第 {index} 步序号不连续")
        action = step.get("action")
        if action == "tool":
            tool = step.get("tool")
            args = step.get("args", {})
            observation = step.get("observation")
            _require(isinstance(tool, str) and bool(tool), f"第 {index} 步工具名无效")
            _require(isinstance(observation, dict), f"第 {index} 步 observation 无效")
            _require(
                step.get("observation_sha256") == _json_digest(observation),
                f"第 {index} 步 observation_sha256 不一致",
            )
            if hard_facts is not None:
                reason = step.get("reason", "")
                _require(isinstance(reason, str), f"第 {index} 步 reason 必须是字符串")
                try:
                    validate_text_guard(reason, f"plan.trace[{index}].reason", hard_facts)
                except ModelOutputError as exc:
                    raise PlanError(str(exc)) from exc
            try:
                data = registry.call(tool, args)
                expected = {"ok": True, "data": data}
            except ToolError as exc:
                expected = {
                    "ok": False,
                    "error": {
                        "code": exc.code,
                        "message": exc.message,
                        "available": exc.available,
                    },
                }
            _require(observation == expected, f"第 {index} 步工具重放结果与记录不一致")
            _require(step.get("ok") is expected["ok"], f"第 {index} 步 ok 与重放结果不一致")
            tool_steps.append(step)
        elif action == "final":
            final_steps += 1
            _require(index == len(trace), "final 必须是 plan.trace 的最后一步")
            expected_observation = {"ok": True, "selected": selected}
            _require(
                step.get("observation") == expected_observation,
                "final 观测与所选差异不一致",
            )
            _require(
                step.get("observation_sha256") == _json_digest(expected_observation),
                "final observation_sha256 不一致",
            )
        else:
            raise PlanError(f"第 {index} 步 action 必须是 tool 或 final")
    _require(final_steps == 1, "plan.trace 必须且只能有一个 final")
    _require(bool(tool_steps), "final 之前必须至少调用一次业务工具")
    successful_steps = [step for step in tool_steps if step.get("ok") is True]
    _require(bool(successful_steps), "plan 必须至少包含一次重放成功的业务工具")
    failed_steps = [step for step in tool_steps if not step.get("ok")]
    _require(
        plan.get("tool_call_count") == len(tool_steps),
        "plan.tool_call_count 与 trace 不一致",
    )
    _require(
        plan.get("failed_tool_count") == len(failed_steps),
        "plan.failed_tool_count 与 trace 不一致",
    )
    return plan


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise PlanError(message)


__all__ = [
    "PlanError",
    "PlanStepLimitError",
    "run_plan",
    "validate_explanations",
    "validate_narrative",
    "validate_plan",
]
