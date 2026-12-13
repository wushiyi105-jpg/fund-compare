# 基金对照 / Fund Comparison

做「同类型横向对照」而非选基. This repository is an independent task tool for the "金融/投资" domain, not a generic chat wrapper.

## Stage

Stage B base flow is implemented. Deterministic rules compute fees, drawdown, Sharpe, holder structure, size and peer ranks. A runtime OpenAI-compatible model selects candidate differences against the user's focus points and explains meaning, trade-offs and provenance. A confirmed result is saved idempotently and exported as JSON/Markdown. Missing model configuration, timeouts, invalid output and unknown references fail explicitly; they never fabricate success.

Stage C (multi-page UI, four capabilities, container delivery, 85-point self-check) has not started. This repository must not be labelled as fully self-checked yet.

## Core model task

> 结合用户关注点选择同类基金差异并解释来源

Formal artifact: 同类基金差异对照卡 (comparison card, JSON/Markdown).

The model may only choose from deterministic candidate differences. Fees, drawdown, Sharpe, holder ratios, size, ranks and gap values are computed by code and cannot be rewritten by the model. `source_refs` and `evidence_refs` must trace back to supplied evidence.

## Quick start

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
python -m fund_compare intake --input examples/fund-compare-case.json --out facts.json
python -m fund_compare compare --input examples/fund-compare-case.json --out comparison.json
python -m fund_compare confirm --review comparison.json --out-dir artifacts
python -m fund_compare show --case-id fund-compare-synthetic-001
uvicorn fund_compare.iface.web:app --reload
```

Configure `LLM_BASE_URL` and `LLM_MODEL` before running the model; `LLM_API_KEY` and `LLM_TIMEOUT` are optional. The endpoint must be OpenAI-compatible at `POST /chat/completions`. `FUND_COMPARE_DB` and `FUND_COMPARE_ARTIFACT_DIR` override local storage.

## Failure semantics

- No model configuration: CLI exits 3, Web returns 503; no formal object is written.
- Model transport failure: explicit failure, no fabricated retry success.
- Invalid JSON, unknown difference, unknown source/evidence, non-integer priority, no user-focus coverage, or unsupported numbers in text: rejected and not saved.
- Tampered model output or hard facts before confirmation: rejected; repeated confirmation of the same `(case_id, input_sha256)` takes effect once.

## Author

Arabella Windsor · GitHub @wuArabella Windsor105-jpg · BeatrizHeinbach@outlook.com
