"""Agent-path tests: tools, plan protocol, explanations, narrative and confirm guards."""
from __future__ import annotations

import copy
import json
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
from conftest import valid_model_output_b
from fastapi.testclient import TestClient

from fund_compare.domain.analysis import compute_hard_facts
from fund_compare.domain.engine import (
    ModelOutputError,
    confirm_card,
    get_card,
    run_agent_compare,
    write_artifacts,
)
from fund_compare.domain.model import validate_text_guard
from fund_compare.domain.plan import PlanError, PlanStepLimitError, run_plan
from fund_compare.domain.tools import ToolError, build_registry
from fund_compare.iface.web import app as web_app

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PATH = ROOT / "examples" / "fund-compare-case.json"


def sample() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


def final_payload() -> dict[str, Any]:
    return {
        "action": "final",
        "summary": (
            "三只基金在综合费率、回撤控制与持有人结构上差异明显，"
            "优先核对低费率与回撤较小的产品，同时留意机构占比变化。"
        ),
        "items": [
            {
                "difference_id": "DIFF_FEE",
                "priority": 5,
                "why_it_matters": "用户关注综合费率，较低费率产品在长期持有中留下的成本空间更大。",
                "tradeoff": "费率更低不等于未来收益更高，仍需结合风险与投资目标核对。",
                "source_note": "综合费率取自产品资料概要，按管理费、托管费与销售服务费合计。",
                "source_refs": ["S1", "S2"],
                "evidence_refs": ["E:total_fee_rate:J002", "E:total_fee_rate:J003"],
            },
            {
                "difference_id": "DIFF_DRAWDOWN",
                "priority": 4,
                "why_it_matters": "用户关注最大回撤，回撤较小的产品在压力情景下净值波动更可控。",
                "tradeoff": "历史回撤不能保证未来表现，需核对统计区间与市场环境。",
                "source_note": "最大回撤取自产品资料概要，统计区间以案例截止日为准。",
                "source_refs": ["S1", "S2"],
                "evidence_refs": ["E:max_drawdown:J002", "E:max_drawdown:J003"],
            },
            {
                "difference_id": "DIFF_HOLDER",
                "priority": 3,
                "why_it_matters": "用户关注持有人结构，机构占比不同的产品申赎节奏会有差异。",
                "tradeoff": "机构占比高也可能带来集中赎回压力，不能单独作为优劣判断。",
                "source_note": "机构与个人占比取自产品资料概要，规则侧已核对合计接近全部份额。",
                "source_refs": ["S1", "S2"],
                "evidence_refs": ["E:institutional_ratio:J003", "E:institutional_ratio:J002"],
            },
        ],
        "explanations": [
            {
                "difference_id": "DIFF_FEE",
                "why": (
                    "费率差异是长期持有中最确定的一类成本差异，"
                    "用户明确关注费率，因此放在最高优先级。"
                ),
                "uncertainty": "费率口径可能随销售渠道与持有期限变化，需要按实际申购路径复核。",
            },
            {
                "difference_id": "DIFF_DRAWDOWN",
                "why": (
                    "回撤差异反映压力情景下的净值波动幅度，"
                    "对关注回撤的用户来说比收益排名更直接。"
                ),
                "uncertainty": "历史区间只覆盖特定市场环境，未来极端行情可能超出这一范围。",
            },
            {
                "difference_id": "DIFF_HOLDER",
                "why": "持有人结构差异会影响申赎节奏，机构占比较高的产品在资金进出上可能更集中。",
                "uncertainty": "占比数据是截面值，无法反映后续申购赎回带来的结构变化。",
            },
        ],
        "narrative": (
            "本卡先由规则复算三只同类基金的费用、回撤、夏普、持有人结构与规模，再由模型选择差异。"
            "第一个差异 DIFF_FEE 说明成本差距，适合作为长期持有的基础核对项；"
            "第二个差异 DIFF_DRAWDOWN 说明压力情景下的波动幅度，需要结合持有期限理解；"
            "第三个差异 DIFF_HOLDER 说明持有人结构不同带来的申赎节奏差异。"
            "三项差异都附有来源与证据编号，可以逐条回到产品资料概要核对；"
            "差异存在并不等于结论成立，仍要结合用户自身的期限、风险承受与资金安排判断。"
            "本卡只做同类横向对照，不做跨类别比较，也不给出任何买卖取向。"
        ),
    }


def final_payload_b() -> dict[str, Any]:
    output = valid_model_output_b()
    return {
        "action": "final",
        "summary": output["summary"],
        "items": output["items"],
        "explanations": [
            {
                "difference_id": "DIFF_FEE",
                "why": (
                    "费率差异是长期持有中最确定的一类成本差异，"
                    "用户明确关注费率，因此仍然放在最高优先级。"
                ),
                "uncertainty": "费率口径可能随销售渠道与持有期限变化，需要按实际申购路径复核。",
            },
            {
                "difference_id": "DIFF_SIZE",
                "why": "规模差异会影响大额申赎的冲击成本，需要结合客户结构与策略容量理解。",
                "uncertainty": "规模数据是截面值，后续净申购与赎回可能改变现有流动性条件。",
            },
        ],
        "narrative": (
            "本卡先由规则复算三只同类基金的费用、回撤、夏普、持有人结构与规模，再由模型选择差异。"
            "第一个差异 DIFF_FEE 说明成本差距，适合作为长期持有的基础核对项；"
            "第二个差异 DIFF_SIZE 说明规模与流动性条件，需要结合大额申赎情景理解。"
            "两项差异都附有来源与证据编号，可以逐条回到产品资料概要核对；"
            "规模更大不必然代表更优，差异存在也不等于结论成立，"
            "仍要结合用户自身的期限、风险承受与资金安排判断。"
            "本卡只做同类横向对照，不做跨类别比较，也不给出任何买卖取向。"
        ),
    }


def tool_payload(tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "action": "tool",
        "tool": tool,
        "args": args or {},
        "reason": f"核对 {tool} 后再决定差异选择",
    }


def queue(server: Any, *replies: dict[str, Any]) -> None:
    server.contents = [json.dumps(reply, ensure_ascii=False) for reply in replies]


def json_digest(value: Any) -> str:
    return sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def sync_plan_meta(
    document: dict[str, Any], trace: list[dict[str, Any]], tool_calls: int, failed: int
) -> None:
    plan = document["plan"]
    plan["trace"] = trace
    plan["step_count"] = len(trace)
    plan["tool_call_count"] = tool_calls
    plan["failed_tool_count"] = failed
    plan["plan_sha256"] = json_digest(trace)
    run = document["model_run"]
    run["plan_sha256"] = plan["plan_sha256"]
    run["step_count"] = plan["step_count"]
    run["tool_call_count"] = plan["tool_call_count"]


def test_agent_runs_tools_then_returns_full_card(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(
        model_endpoint,
        tool_payload("case_profile"),
        tool_payload("difference_detail", {"difference_id": "DIFF_FEE"}),
        final_payload(),
    )
    document = run_agent_compare(sample())
    assert document["stage"] == "agent"
    assert document["schema_version"] == "0.3"
    assert document["plan"]["step_count"] == 3
    assert document["plan"]["tool_call_count"] == 2
    assert document["plan"]["failed_tool_count"] == 0
    assert [step["tool"] for step in document["plan"]["trace"][:2]] == [
        "case_profile",
        "difference_detail",
    ]
    assert [cap["capability"] for cap in document["capabilities"]] == [
        "判断",
        "解释",
        "生成",
        "规划",
    ]
    assert document["comparison"]["selected_count"] == 3
    assert len(document["explanations"]) == 3
    assert len(document["narrative"]) >= 200
    assert document["model_run"]["output_sha256"] == document["comparison"]["output_sha256"]

    record, created = confirm_card(document)
    assert created is True
    assert record["stage"] == "agent"
    assert record["schema_version"] == "0.3"
    json_path, md_path = write_artifacts(record, tmp_path / "artifacts")
    md = md_path.read_text(encoding="utf-8")
    assert "## 执行轨迹" in md
    assert "## 模型叙述" in md
    assert "DIFF_FEE" in md
    assert json_path.exists()


def test_unknown_tool_failure_is_observed_and_retried(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(
        model_endpoint,
        tool_payload("fund_ranking", {"metric": "fee"}),
        tool_payload("metric_compare", {"metric": "total_fee_rate"}),
        final_payload(),
    )
    document = run_agent_compare(sample())
    first = document["plan"]["trace"][0]
    assert first["ok"] is False
    assert first["observation"]["error"]["code"] == "unknown_tool"
    assert "case_profile" in first["observation"]["error"]["available"]
    assert document["plan"]["failed_tool_count"] == 1


def test_final_before_any_tool_is_rejected(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(model_endpoint, final_payload())
    with pytest.raises(PlanError) as excinfo:
        run_agent_compare(sample())
    assert "final 之前" in str(excinfo.value)


def test_step_limit_is_enforced(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(model_endpoint, *[tool_payload("case_profile")] * 6)
    with pytest.raises(PlanStepLimitError):
        run_agent_compare(sample())


def test_narrative_with_recommendation_wording_is_rejected(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    payload = final_payload()
    payload["narrative"] = payload["narrative"] + "因此推荐优先关注第一只产品。"
    queue(model_endpoint, tool_payload("case_profile"), payload)
    with pytest.raises(ModelOutputError) as excinfo:
        run_agent_compare(sample())
    assert "推荐" in str(excinfo.value)


def test_explanations_must_cover_every_selected_difference(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    payload = final_payload()
    payload["explanations"] = payload["explanations"][:2]
    queue(model_endpoint, tool_payload("case_profile"), payload)
    with pytest.raises(ModelOutputError):
        run_agent_compare(sample())


def test_confirm_rejects_narrative_tampered_after_model(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(model_endpoint, tool_payload("case_profile"), final_payload())
    document = run_agent_compare(sample())
    document["narrative"] = document["narrative"] + "建议直接买入第一只。"
    with pytest.raises(ModelOutputError):
        confirm_card(document)


def test_confirm_rejects_tampered_explanations_and_writes_nothing(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(model_endpoint, tool_payload("case_profile"), final_payload())
    document = run_agent_compare(sample())
    document["explanations"][0]["why"] = (
        "这是一段被替换的解释，应该被确认门禁拒绝而不能写入正式库。" * 3
    )
    with pytest.raises(ModelOutputError, match="explanations"):
        confirm_card(document)
    assert get_card(sample()["case_id"]) is None


def test_confirm_rejects_rehashed_plan_observation_and_counters(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(model_endpoint, tool_payload("case_profile"), final_payload())
    document = run_agent_compare(sample())
    tampered = copy.deepcopy(document)
    trace = tampered["plan"]["trace"]
    trace[0]["observation"]["data"]["case_id"] = "TAMPERED-CASE"
    trace[0]["observation_sha256"] = json_digest(trace[0]["observation"])
    tampered["plan"]["plan_sha256"] = json_digest(trace)
    tampered["model_run"]["plan_sha256"] = tampered["plan"]["plan_sha256"]
    with pytest.raises(ModelOutputError, match="重放"):
        confirm_card(tampered)
    assert get_card(sample()["case_id"]) is None

    tampered = copy.deepcopy(document)
    tampered["plan"]["tool_call_count"] += 1
    with pytest.raises(ModelOutputError, match="tool_call_count"):
        confirm_card(tampered)
    assert get_card(sample()["case_id"]) is None


def test_confirm_rejects_stage_downgrade(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(model_endpoint, tool_payload("case_profile"), final_payload())
    document = run_agent_compare(sample())
    tampered = copy.deepcopy(document)
    tampered["stage"] = "base"
    with pytest.raises(ModelOutputError, match="base"):
        confirm_card(tampered)
    assert get_card(sample()["case_id"]) is None


def test_confirm_rejects_number_from_another_metric(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(model_endpoint, tool_payload("case_profile"), final_payload())
    document = run_agent_compare(sample())
    tampered = copy.deepcopy(document)
    tampered["model_output"]["items"][0]["why_it_matters"] = (
        "用户关注综合费率，但这里写成最大回撤 28.60% 的事实，应被指标绑定门禁拒绝。"
    )
    with pytest.raises(ModelOutputError, match="28.60"):
        confirm_card(tampered)
    assert get_card(sample()["case_id"]) is None


def test_text_guard_binds_nearest_fund_and_operation_days() -> None:
    facts = compute_hard_facts(sample())
    validate_text_guard(
        "J002综合费率为1.5%，J003综合费率为2.1%；近3年，持有30天。",
        "summary",
        facts,
    )
    with pytest.raises(ModelOutputError, match="2.1"):
        validate_text_guard(
            "J002综合费率为2.1%，J003综合费率为1.5%。", "summary", facts
        )
    with pytest.raises(ModelOutputError, match="3.2"):
        validate_text_guard("J002规模为3.2亿元。", "summary", facts)


def test_confirm_rejects_reversed_fund_value(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(model_endpoint, tool_payload("case_profile"), final_payload())
    document = run_agent_compare(sample())
    tampered = copy.deepcopy(document)
    tampered["model_output"]["summary"] = "J002 综合费率为 2.1%，需要核对。"
    with pytest.raises(ModelOutputError, match="2.1"):
        confirm_card(tampered)
    assert get_card(sample()["case_id"]) is None


def test_confirm_rejects_final_only_plan_with_synced_metadata(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(model_endpoint, tool_payload("case_profile"), final_payload())
    document = run_agent_compare(sample())
    tampered = copy.deepcopy(document)
    final = copy.deepcopy(tampered["plan"]["trace"][-1])
    final["step"] = 1
    sync_plan_meta(tampered, [final], 0, 0)
    with pytest.raises(ModelOutputError, match="final 之前"):
        confirm_card(tampered)
    assert get_card(sample()["case_id"]) is None


def test_confirm_rejects_all_failed_tool_plan_with_synced_metadata(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(model_endpoint, tool_payload("case_profile"), final_payload())
    document = run_agent_compare(sample())
    tampered = copy.deepcopy(document)
    registry = build_registry(compute_hard_facts(sample()))
    try:
        registry.call("metric_compare", {"metric": "ZZZ"})
    except ToolError as exc:
        failed = {
            "ok": False,
            "error": {
                "code": exc.code,
                "message": exc.message,
                "available": exc.available,
            },
        }
    failed_step = copy.deepcopy(tampered["plan"]["trace"][0])
    failed_step.update(
        {
            "step": 1,
            "tool": "metric_compare",
            "args": {"metric": "ZZZ"},
            "reason": "先查错误指标代码",
            "ok": False,
            "observation": failed,
            "observation_sha256": json_digest(failed),
        }
    )
    final = copy.deepcopy(tampered["plan"]["trace"][-1])
    final["step"] = 2
    sync_plan_meta(tampered, [failed_step, final], 1, 1)
    with pytest.raises(ModelOutputError, match="至少包含一次重放成功"):
        confirm_card(tampered)
    assert get_card(sample()["case_id"]) is None


def test_confirm_rejects_actual_six_step_plan_with_synced_metadata(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    queue(model_endpoint, tool_payload("case_profile"), final_payload())
    document = run_agent_compare(sample())
    tampered = copy.deepcopy(document)
    registry = build_registry(compute_hard_facts(sample()))
    observation = {"ok": True, "data": registry.call("case_profile", {})}
    steps = [
        {
            "step": index,
            "action": "tool",
            "tool": "case_profile",
            "args": {},
            "reason": "补充核对",
            "ok": True,
            "observation": observation,
            "observation_sha256": json_digest(observation),
        }
        for index in range(1, 6)
    ]
    final = copy.deepcopy(tampered["plan"]["trace"][-1])
    final["step"] = 6
    sync_plan_meta(tampered, [*steps, final], 5, 0)
    with pytest.raises(ModelOutputError, match="实际步数超过"):
        confirm_card(tampered)
    assert get_card(sample()["case_id"]) is None


def test_stage_c_two_outputs_and_recovery_evidence(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = sample()
    out = ROOT / "test-evidence" / "stage-c"
    out.mkdir(parents=True, exist_ok=True)
    turns_a = [
        tool_payload("case_profile"),
        tool_payload("difference_detail", {"difference_id": "DIFF_FEE"}),
        final_payload(),
    ]
    turns_b = [
        tool_payload("case_profile"),
        tool_payload("difference_detail", {"difference_id": "DIFF_FEE"}),
        final_payload_b(),
    ]
    queue(model_endpoint, *turns_a, *turns_b)

    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "a.db"))
    doc_a = run_agent_compare(case)
    requests_a = list(model_endpoint.requests[:3])
    record_a, created_a = confirm_card(doc_a)
    assert created_a is True

    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "b.db"))
    doc_b = run_agent_compare(case)
    requests_b = list(model_endpoint.requests[3:])
    record_b, created_b = confirm_card(doc_b)
    assert created_b is True
    assert doc_a["input_sha256"] == doc_b["input_sha256"]
    assert doc_a["model_run"]["output_sha256"] != doc_b["model_run"]["output_sha256"]
    assert record_a["id"] != record_b["id"]
    assert [item["difference_id"] for item in doc_a["comparison"]["items"]] != [
        item["difference_id"] for item in doc_b["comparison"]["items"]
    ]

    _json_a, md_a = write_artifacts(record_a, out / "a")
    _json_b, md_b = write_artifacts(record_b, out / "b")
    files = {
        "input.json": case,
        "doc-a.json": doc_a,
        "doc-b.json": doc_b,
        "record-a.json": record_a,
        "record-b.json": record_b,
        "requests-responses.json": {
            "a": {
                "requests": requests_a,
                "responses": turns_a,
            },
            "b": {
                "requests": requests_b,
                "responses": turns_b,
            },
        },
    }
    for name, value in files.items():
        (out / name).write_text(
            json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    hard = compute_hard_facts(case)
    recovery_turns = [
        tool_payload("fund_ranking", {"metric": "fee"}),
        tool_payload("case_profile"),
        final_payload(),
    ]

    def recovery_chat(_: Any) -> dict[str, Any]:
        return recovery_turns.pop(0)

    recovery = run_plan(hard, build_registry(hard), recovery_chat)
    recovery_path = out / "recovery.json"
    recovery_path.write_text(
        json.dumps(
            {
                "failed_then_recovered": recovery["plan"]["failed_tool_count"] == 1,
                "plan": recovery["plan"],
                "selected": [item["difference_id"] for item in recovery["review"]["items"]],
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    manifest_files = {}
    for path in sorted(out.rglob("*")):
        if path.is_file() and path.name != "manifest.json":
            manifest_files[path.relative_to(out).as_posix()] = sha256(
                path.read_bytes()
            ).hexdigest()
    manifest = {
        "task_id": "next40-02-fund-compare-fix-bb621cd-20261214",
        "base_delivery": "bb621cd52a15d0b07d516bb397140528fd74cc2a",
        "input_sha256": doc_a["input_sha256"],
        "same_input": doc_a["input_sha256"] == doc_b["input_sha256"],
        "different_model_outputs": (
            doc_a["model_run"]["output_sha256"] != doc_b["model_run"]["output_sha256"]
        ),
        "selected_a": [item["difference_id"] for item in doc_a["comparison"]["items"]],
        "selected_b": [item["difference_id"] for item in doc_b["comparison"]["items"]],
        "plan_a_sha256": doc_a["plan"]["plan_sha256"],
        "plan_b_sha256": doc_b["plan"]["plan_sha256"],
        "formal_object_ids": [record_a["id"], record_b["id"]],
        "markdown_sha256": {
            "a": sha256(md_a.read_bytes()).hexdigest(),
            "b": sha256(md_b.read_bytes()).hexdigest(),
        },
        "recovery": {
            "failed_tool_count": recovery["plan"]["failed_tool_count"],
            "tool_call_count": recovery["plan"]["tool_call_count"],
        },
        "files": manifest_files,
    }
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    assert recovery["plan"]["failed_tool_count"] == 1
    assert manifest["same_input"] is True
    assert manifest["different_model_outputs"] is True


def test_tool_registry_rejects_bad_arguments(tmp_path: Path) -> None:
    from fund_compare.domain.engine import build_draft

    hard = build_draft(sample())["hard_facts"]
    registry = build_registry(hard)
    with pytest.raises(ToolError) as excinfo:
        registry.call("fund_profile", {"code": 123})
    assert excinfo.value.code == "bad_args"
    with pytest.raises(ToolError) as excinfo:
        registry.call("fund_profile", {"code": "J002", "extra": "x"})
    assert "extra" in str(excinfo.value)
    with pytest.raises(ToolError) as excinfo:
        registry.call("evidence_lookup", {"ref": "E:total_fee_rate:J999"})
    assert excinfo.value.code == "not_found"
    assert registry.call("case_profile", {})["candidate_count"] == 6


def test_agent_http_end_to_end_confirm_and_export(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    monkeypatch.setenv("FUND_COMPARE_KEY_FILE", str(tmp_path / "model.key"))
    monkeypatch.setenv("FUND_COMPARE_ARTIFACT_DIR", str(tmp_path / "artifacts"))
    queue(model_endpoint, tool_payload("case_profile"), final_payload())
    client = TestClient(web_app)

    assert client.get("/").status_code == 200
    for path in ("/app", "/cases", "/assistant", "/settings/ai", "/help"):
        assert client.get(path).status_code == 200, path

    response = client.post("/api/agent", json=sample())
    assert response.status_code == 200, response.text
    document = response.json()
    assert document["stage"] == "agent"

    confirm = client.post("/api/confirm", json={"review": document})
    assert confirm.status_code == 200, confirm.text
    saved = confirm.json()
    assert saved["created"] is True

    detail = client.get(f"/cases/{saved['id']}")
    assert detail.status_code == 200
    assert "执行轨迹" in detail.text

    md = client.get(saved["markdown_url"])
    assert md.status_code == 200
    assert "模型叙述" in md.text

    stats = client.get("/api/stats").json()["stats"]
    assert stats["cards"] == 1

    settings = client.post(
        "/api/settings",
        json={
            "base_url": "https://example.com/v1",
            "model": "demo-model",
            "api_key": "sk-test-1234",
        },
    )
    assert settings.status_code == 200
    masked = settings.json()["saved"]["api_key_masked"]
    assert masked == "••••1234"
