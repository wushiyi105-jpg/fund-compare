"""FastAPI entry point for fund_compare: intake, model comparison, confirm and downloads."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates

from fund_compare import __version__
from fund_compare.domain.engine import (
    CaseValidationError,
    ModelConfigError,
    ModelOutputError,
    ModelTransportError,
    StoreError,
    artifact_dir,
    build_draft,
    confirm_card,
    get_card,
    get_card_by_id,
    model_status,
    run_model_compare,
    write_artifacts,
)
from fund_compare.domain.render import render_markdown

BASE_DIR = Path(__file__).resolve().parents[1]
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
app = FastAPI(title="fund_compare 基金对照", version=__version__)


def _sample_text() -> str:
    sample = BASE_DIR.parent / "examples" / "fund-compare-case.json"
    try:
        return sample.read_text(encoding="utf-8")
    except OSError:
        return "{}"


@app.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "version": __version__,
            "sample_json": _sample_text(),
            "model_status": model_status(),
        },
    )


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    return {
        "status": "ok",
        "version": __version__,
        "artifact_kind": "同类基金差异对照卡",
        "model": model_status(),
    }


@app.post("/api/intake")
@app.post("/intake")
def intake(case: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    """Return deterministic fund facts only; no model is called."""
    try:
        return build_draft(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/compare")
def api_compare(case: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    try:
        return run_model_compare(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=f"输入无效：{exc}") from exc
    except ModelConfigError as exc:
        raise HTTPException(status_code=503, detail=f"模型未配置：{exc}") from exc
    except ModelTransportError as exc:
        raise HTTPException(status_code=502, detail=f"模型端点失败：{exc}") from exc
    except ModelOutputError as exc:
        raise HTTPException(status_code=422, detail=f"模型输出未通过校验：{exc}") from exc


@app.post("/api/confirm")
def api_confirm(payload: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    document = payload.get("review")
    if not isinstance(document, dict):
        raise HTTPException(status_code=422, detail="请求体需要 review 对象")
    try:
        record, created = confirm_card(document)
    except ModelOutputError as exc:
        raise HTTPException(status_code=422, detail=f"确认校验失败：{exc}") from exc
    except StoreError as exc:
        raise HTTPException(status_code=500, detail=f"保存失败：{exc}") from exc
    artifacts = write_artifacts(record, artifact_dir())
    return {
        "id": record["id"],
        "case_id": record["case_id"],
        "status": record["status"],
        "created": created,
        "review": record,
        "json_url": f"/download/{record['id']}.json",
        "markdown_url": f"/download/{record['id']}.md",
        "artifacts": [str(path) for path in artifacts],
    }


@app.get("/api/cards/{case_id}")
def api_card_history(case_id: str) -> dict[str, Any]:
    record = get_card(case_id)
    if record is None:
        raise HTTPException(status_code=404, detail="未找到已确认对照卡")
    return record


def _download(record_id: str, suffix: str) -> Response:
    record = get_card_by_id(record_id)
    if record is None:
        raise HTTPException(status_code=404, detail="未找到已确认对照卡")
    safe_case = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in record["case_id"])[:80]
    filename = f"{safe_case}-差异对照卡.{suffix}"
    ascii_case = "".join(
        ch if ch.isascii() and (ch.isalnum() or ch in "-_") else "_"
        for ch in record["case_id"]
    )[:80] or "case"
    ascii_filename = f"{ascii_case}-comparison.{suffix}"
    if suffix == "json":
        body = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        media = "application/json; charset=utf-8"
    else:
        body = render_markdown(record)
        media = "text/markdown; charset=utf-8"
    return Response(
        content=body,
        media_type=media,
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_filename}"; '
                f"filename*=UTF-8''{quote(filename, safe='')}"
            )
        },
    )


@app.get("/download/{record_id}.json")
def download_json(record_id: str) -> Response:
    return _download(record_id, "json")


@app.get("/download/{record_id}.md")
def download_markdown(record_id: str) -> Response:
    return _download(record_id, "md")
