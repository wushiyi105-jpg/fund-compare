"""Contract tests for fund_compare fund facts and input validation."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from fund_compare.domain.engine import CaseValidationError, build_draft, canonical_digest
from fund_compare.iface.cli import app
from fund_compare.iface.web import app as web_app

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PATH = ROOT / "examples" / "fund-compare-case.json"
runner = CliRunner()
client = TestClient(web_app)


def sample() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


def test_sample_is_synthetic_and_complete() -> None:
    case = sample()
    assert case["case_id"] == "fund-compare-synthetic-001"
    assert case["facts"]["synthetic"] is True
    assert len(case["facts"]["funds"]) == 3
    assert case["sources"]
    assert case["user_focus"]


def test_draft_has_hard_facts_and_candidates() -> None:
    draft = build_draft(sample())
    assert draft["status"] == "facts_ready"
    assert draft["artifact_kind"] == "同类基金差异对照卡"
    assert draft["hard_facts"]["fund_count"] == 3
    assert draft["hard_facts"]["candidate_count"] == 6
    assert draft["hard_facts"]["user_focus"] == ["fee", "drawdown", "holder_structure"]
    assert draft["hard_facts"]["focus_points"][0]["label"] == "综合费率"
    assert len(draft["input_sha256"]) == 64


def test_fee_rank_and_gap_are_deterministic() -> None:
    hard = build_draft(sample())["hard_facts"]
    assert hard["ranks"]["total_fee_rate"][0]["fund_code"] == "J002"
    assert hard["ranks"]["max_drawdown"][0]["fund_code"] == "J002"
    fee = next(item for item in hard["candidates"] if item["difference_id"] == "DIFF_FEE")
    assert fee["lower"]["fund_code"] == "J002"
    assert fee["higher"]["fund_code"] == "J003"
    assert fee["gap"]["value"] == 0.006
    assert "60bp" in fee["gap"]["display"]


def test_missing_sources_is_rejected() -> None:
    case = sample()
    case["sources"] = []
    try:
        build_draft(case)
    except CaseValidationError as exc:
        assert "sources" in str(exc)
    else:
        raise AssertionError("empty sources must be rejected")


def test_mixed_category_is_rejected() -> None:
    case = sample()
    case["facts"]["funds"][0]["category"] = "债券型基金"
    try:
        build_draft(case)
    except CaseValidationError as exc:
        assert "同类对照" in str(exc)
    else:
        raise AssertionError("mixed category must be rejected")


def test_unknown_source_is_rejected() -> None:
    case = sample()
    case["facts"]["funds"][0]["source_id"] = "S9"
    try:
        build_draft(case)
    except CaseValidationError as exc:
        assert "source_id" in str(exc)
    else:
        raise AssertionError("unknown source must be rejected")


def test_holder_ratios_must_sum_to_one() -> None:
    case = sample()
    case["facts"]["funds"][0]["holders"]["individual_ratio"] = 0.5
    try:
        build_draft(case)
    except CaseValidationError as exc:
        assert "持有人占比" in str(exc)
    else:
        raise AssertionError("holder ratios must sum to one")


def test_digest_is_stable() -> None:
    case = sample()
    assert canonical_digest(case) == canonical_digest(sample())


def test_cli_writes_facts(tmp_path: Path) -> None:
    out = tmp_path / "facts.json"
    result = runner.invoke(app, ["intake", "--input", str(SAMPLE_PATH), "--out", str(out)])
    assert result.exit_code == 0, result.output
    draft = json.loads(out.read_text(encoding="utf-8"))
    assert draft["status"] == "facts_ready"
    assert draft["hard_facts"]["candidate_count"] == 6


def test_web_intake_rejects_empty_sources() -> None:
    case = sample()
    case["sources"] = []
    response = client.post("/api/intake", json=case)
    assert response.status_code == 422
    assert "sources" in response.json()["detail"]
