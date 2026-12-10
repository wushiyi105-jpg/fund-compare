"""Model path, guards and no-fake-success tests for fund_compare."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from fund_compare.domain.engine import (
    ModelConfigError,
    ModelOutputError,
    ModelTransportError,
    confirm_card,
    get_card,
    run_model_compare,
)
from fund_compare.domain.model import model_status

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PATH = ROOT / "examples" / "fund-compare-case.json"


def sample() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


def output_from(server: Any) -> dict[str, Any]:
    return json.loads(server.content)


def test_model_selects_candidates_and_sorts_by_priority(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    document = run_model_compare(sample())
    assert document["status"] == "model_compared"
    assert document["model_run"]["model"] == "synthetic-model"
    assert document["comparison"]["selected_count"] == 3
    assert document["comparison"]["candidate_count"] == 6
    assert [item["difference_id"] for item in document["comparison"]["items"]] == [
        "DIFF_FEE",
        "DIFF_DRAWDOWN",
        "DIFF_HOLDER",
    ]
    assert document["comparison"]["items"][0]["priority"] == 5
    assert document["comparison"]["items"][0]["lower"]["fund_code"] == "J002"
    assert document["comparison"]["deferred_differences"] == [
        "DIFF_RETURN",
        "DIFF_SHARPE",
        "DIFF_SIZE",
    ]
    assert document["comparison"]["output_sha256"] == document["model_run"]["output_sha256"]
    request = model_endpoint.last_request
    assert request["model"] == "synthetic-model"
    user_payload = json.loads(request["messages"][1]["content"])
    assert "hard_facts" in user_payload
    assert user_payload["task"].startswith("结合用户关注点")


def test_confirmation_is_idempotent(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    document = run_model_compare(sample())
    first, created = confirm_card(document)
    second, created_again = confirm_card(document)
    assert created is True
    assert created_again is False
    assert first["id"] == second["id"]
    assert first["status"] == "confirmed"
    assert get_card(first["case_id"])["id"] == first["id"]


def test_unknown_difference_and_non_integer_priority_are_rejected(
    model_endpoint: Any,
) -> None:
    output = output_from(model_endpoint)
    output["items"][0]["difference_id"] = "DIFF_EVIL"
    model_endpoint.content = json.dumps(output, ensure_ascii=False)
    with pytest.raises(ModelOutputError, match="不在候选差异"):
        run_model_compare(sample())

    output = output_from(model_endpoint)
    output["items"][0]["difference_id"] = "DIFF_FEE"
    output["items"][0]["priority"] = 4.5
    model_endpoint.content = json.dumps(output, ensure_ascii=False)
    with pytest.raises(ModelOutputError, match="整数"):
        run_model_compare(sample())


def test_unknown_source_reference_is_rejected(model_endpoint: Any) -> None:
    output = output_from(model_endpoint)
    output["items"][0]["source_refs"] = ["S9"]
    model_endpoint.content = json.dumps(output, ensure_ascii=False)
    with pytest.raises(ModelOutputError, match="未知来源"):
        run_model_compare(sample())


def test_unsupported_number_is_rejected(model_endpoint: Any) -> None:
    output = output_from(model_endpoint)
    output["summary"] = "合成摘要：费率差值为 9.9%，需要进一步核实。"
    model_endpoint.content = json.dumps(output, ensure_ascii=False)
    with pytest.raises(ModelOutputError, match="未经硬事实支持的数字"):
        run_model_compare(sample())


def test_output_must_cover_user_focus(model_endpoint: Any) -> None:
    output = {
        "summary": "只比较规模和收益，不覆盖用户关注点。",
        "items": [
            {
                "difference_id": "DIFF_SIZE",
                "priority": 5,
                "why_it_matters": "规模差异会影响申赎冲击。",
                "tradeoff": "规模大小不能单独判断优劣。",
                "source_note": "规模取自产品资料概要。",
                "source_refs": ["S1", "S2"],
                "evidence_refs": ["E:size_cny:J003", "E:size_cny:J002"],
            },
            {
                "difference_id": "DIFF_RETURN",
                "priority": 4,
                "why_it_matters": "收益差异反映历史表现。",
                "tradeoff": "历史收益不能保证未来表现。",
                "source_note": "收益取自产品资料概要。",
                "source_refs": ["S1", "S2"],
                "evidence_refs": [
                    "E:annualized_3y_return:J002",
                    "E:annualized_3y_return:J003",
                ],
            },
        ],
    }
    model_endpoint.content = json.dumps(output, ensure_ascii=False)
    with pytest.raises(ModelOutputError, match="关注点"):
        run_model_compare(sample())


def test_http_failure_is_explicit(model_endpoint: Any) -> None:
    model_endpoint.forced_status = 500
    with pytest.raises(ModelTransportError, match="HTTP 500"):
        run_model_compare(sample())


def test_no_model_config_fails_without_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    with pytest.raises(ModelConfigError):
        run_model_compare(sample())
    assert get_card("fund-compare-synthetic-001") is None
    assert model_status()["configured"] is False


def test_tampered_output_is_rejected_on_confirm(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    document = run_model_compare(sample())
    document["model_output"]["items"][0]["why_it_matters"] = "确认前被偷偷改过"
    with pytest.raises(ModelOutputError, match="确认前被修改"):
        confirm_card(document)


def test_tampered_hard_facts_are_rejected_on_confirm(
    model_endpoint: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FUND_COMPARE_DB", str(tmp_path / "cards.db"))
    document = run_model_compare(sample())
    document["hard_facts"]["funds"][0]["total_fee_rate"] = 0.0
    with pytest.raises(ModelOutputError, match="硬事实被修改"):
        confirm_card(document)
