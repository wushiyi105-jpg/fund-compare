# 基金对照

做「同类型横向对照」而非选基. This repository is an independent task tool for the "金融/投资" domain, not a generic chat wrapper.

## Stage

Stage A: original repository skeleton. The runtime model path is not implemented yet. The CLI and Web entry points currently validate input, summarize deterministic facts, and emit a `model_pending` draft only. Stage B will add the real model call, confirmation, persistence, and export.

## Core model task

> 结合用户关注点选择同类基金差异并解释来源

Formal artifact: 同类基金差异对照卡

The model performs semantic judgement, evidence selection, attribution, routing, or generation. Amounts, ratios, thresholds, and eligibility are computed by code first and cannot be rewritten by the model. Missing model configuration, timeouts, invalid output, and unknown references keep an explicit failure state; they never fabricate success.

## Quick start

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
python -m jijin intake --input examples/jijin-case.json --out draft.json
uvicorn jijin.iface.web:app --reload
```

## Author

Dazhao · GitHub @wushiyi105-jpg · 17382987315
