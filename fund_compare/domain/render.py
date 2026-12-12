"""Markdown export for a confirmed fund comparison card."""
from __future__ import annotations

from typing import Any


def _pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def _fund_row(fund: dict[str, Any]) -> str:
    return (
        f"| `{fund['code']}` {fund['name']} | {fund['total_fee_rate'] * 100:.2f}% "
        f"({fund['total_fee_bp']:.0f}bp) | {_pct(fund['max_drawdown'])} | "
        f"{fund['sharpe_3y']:.2f} | {_pct(fund['institutional_ratio'])} | "
        f"{fund['size_yi']:.2f}亿元 | {_pct(fund['annualized_3y_return'])} |"
    )


def render_markdown(record: dict[str, Any]) -> str:
    comparison = record["comparison"]
    hard = record["hard_facts"]
    lines = [
        f"# 同类基金差异对照卡 · {record['case_id']}",
        "",
        f"- 状态：已确认（`{record['status']}`）",
        f"- 基金类别：{hard['category']}；数据截止：{hard['as_of']}",
        f"- 输入 SHA-256：`{record['input_sha256']}`",
        f"- 硬事实 SHA-256：`{hard['hard_facts_sha256']}`",
        f"- 模型：`{record['model_run']['model']}`",
        f"- 模型 run：`{record['model_run']['run_id']}`",
        f"- 模型输出 SHA-256：`{record['model_run']['output_sha256']}`",
        f"- 确认时间：{record['confirmed_at']}",
        "",
        "## 对照摘要",
        "",
        comparison["summary"],
        "",
        "用户关注点：" + "、".join(point["label"] for point in hard["focus_points"]) + "。",
        "",
        f"共选择 {comparison['selected_count']} / {comparison['candidate_count']} 条候选差异；"
        "未选择项列在文末，供人工决定是否补充。",
        "",
        "## 同类基金硬事实",
        "",
        "| 基金 | 综合费率 | 最大回撤 | 三年夏普 | 机构占比 | 规模 | 三年年化 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    lines.extend(_fund_row(fund) for fund in hard["funds"])
    lines.extend(["", "## 按优先级排序的差异", ""])
    for index, item in enumerate(comparison["items"], start=1):
        lines.extend(
            [
                f"### {index}. {item['title']}（优先级 {item['priority']}/5）",
                "",
                f"- 差异编号：`{item['difference_id']}`；关注点：{item['focus_label']}",
                f"- 较低端：`{item['lower']['fund_code']}` {item['lower']['fund_name']} "
                f"= {item['lower']['display']}（同类第 {item['lower']['rank']}）",
                f"- 较高端：`{item['higher']['fund_code']}` {item['higher']['fund_name']} "
                f"= {item['higher']['display']}（同类第 {item['higher']['rank']}）",
                f"- 差异：{item['gap']['display']}",
                f"- 模型解释：{item['why_it_matters']}",
                f"- 取舍说明：{item['tradeoff']}",
                f"- 来源解释：{item['source_note']}",
                "- 证据：",
            ]
        )
        for evidence in item["evidence"]:
            lines.append(
                f"  - `{evidence['ref']}` {evidence['fund_name']} {evidence['label']} "
                f"= {evidence['display']}（{evidence['source_name']} / "
                f"{evidence['source_version']}）"
            )
        lines.append("")
    if record.get("stage") == "agent":
        lines.extend(
            [
                "## 模型叙述",
                "",
                record.get("narrative", ""),
                "",
                "## 逐项解释与不确定性",
                "",
            ]
        )
        for item in record.get("explanations", []):
            lines.extend(
                [
                    f"- `{item['difference_id']}`",
                    f"  - 为什么重要：{item['why']}",
                    f"  - 不确定之处：{item['uncertainty']}",
                ]
            )
        plan = record.get("plan", {})
        lines.extend(
            [
                "",
                "## 执行轨迹",
                "",
                f"- 工具版本：`{plan.get('tool_version')}`；步数 {plan.get('step_count')} / "
                f"上限 {plan.get('max_steps')}；工具调用 {plan.get('tool_call_count')} 次"
                f"（失败 {plan.get('failed_tool_count')} 次）",
                "",
            ]
        )
        for step in plan.get("trace", []):
            obs = step.get("observation", {})
            detail = ""
            if step.get("action") == "tool":
                detail = step.get("tool", "") + " " + str(step.get("args", {}))
            else:
                detail = "final"
            lines.append(
                f"- 第 {step.get('step')} 步：{step.get('action')} {detail} "
                f"（{'成功' if obs.get('ok') else '失败'}）"
            )
    if comparison.get("deferred_differences"):
        lines.extend(
            [
                "## 模型未选择但规则生成的候选差异",
                "",
                ", ".join(f"`{item}`" for item in comparison["deferred_differences"]),
                "",
                "未选择不等于已排除；如人工需要，可要求模型补充说明或修改来源后重跑。",
                "",
            ]
        )
    lines.extend(
        [
            "## 边界",
            "",
            "- 费率、回撤、夏普、持有人占比、规模与排名由硬规则先算；"
            "模型只选择差异、解释含义、取舍和来源。",
            "- 本结果基于合成或用户提供的授权数据，只做同类型横向对照，"
            "不构成选基建议、收益承诺或投资建议。",
            "- 未附来源或未注明截止日的数据不得直接用于真实投资决策。",
            "",
        ]
    )
    return "\n".join(lines)
