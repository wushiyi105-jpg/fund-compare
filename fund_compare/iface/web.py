"""FastAPI entry point for fund_compare: intake, agent comparison, confirm and downloads."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from fund_compare import __version__
from fund_compare.domain.ai_settings import (
    SettingsError,
    apply_env,
    clear_key,
    probe_saved,
    save_settings,
    settings_view,
)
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
    list_recent,
    model_status,
    run_agent_compare,
    run_model_compare,
    stats,
    write_artifacts,
)
from fund_compare.domain.render import render_markdown

BASE_DIR = Path(__file__).resolve().parents[1]
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
app = FastAPI(title="fund_compare 基金对照", version=__version__)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

_BOOTED = {"done": False}


def _boot() -> None:
    """Load saved BYOK settings once, without touching model files at import time."""
    if _BOOTED["done"]:
        return
    _BOOTED["done"] = True
    apply_env()


@app.middleware("http")
async def boot_settings(request: Request, call_next: Any) -> Any:
    _boot()
    return await call_next(request)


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
        name="landing.html",
        context={"version": __version__, "page": "landing", "model_status": model_status()},
    )


@app.get("/app", response_class=HTMLResponse)
def workbench(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="app_home.html",
        context={
            "version": __version__,
            "page": "app",
            "stats": stats(),
            "recent": list_recent(6),
            "model_status": model_status(),
        },
    )


@app.get("/cases", response_class=HTMLResponse)
def cases_page(request: Request) -> HTMLResponse:
    cards = list_recent(100)
    return templates.TemplateResponse(
        request=request,
        name="cases.html",
        context={"version": __version__, "page": "cases", "cards": cards, "total": len(cards)},
    )


@app.get("/cases/{record_id}", response_class=HTMLResponse)
def case_detail(request: Request, record_id: str) -> HTMLResponse:
    record = get_card_by_id(record_id)
    if record is None:
        raise HTTPException(status_code=404, detail="未找到已确认对照卡")
    return templates.TemplateResponse(
        request=request,
        name="case_detail.html",
        context={"version": __version__, "page": "cases", "record": record},
    )


@app.get("/assistant", response_class=HTMLResponse)
def assistant(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="assistant.html",
        context={
            "version": __version__,
            "page": "assistant",
            "sample_json": _sample_text(),
            "model_status": model_status(),
        },
    )


@app.get("/settings/ai", response_class=HTMLResponse)
def settings_page(request: Request) -> HTMLResponse:
    view = settings_view()
    return templates.TemplateResponse(
        request=request,
        name="settings_ai.html",
        context={
            "version": __version__,
            "page": "settings",
            "saved": view["saved"],
            "status": view["status"],
        },
    )


@app.get("/help", response_class=HTMLResponse)
def help_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="help.html",
        context={"version": __version__, "page": "help"},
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


@app.post("/api/agent")
def api_agent(case: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    """Full agent path: tools, plan, explanations and narrative in one task."""
    try:
        return run_agent_compare(case)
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


@app.get("/api/stats")
def api_stats() -> dict[str, Any]:
    return {"stats": stats(), "model": model_status()}


@app.get("/api/settings")
def api_settings() -> dict[str, Any]:
    view = settings_view()
    return {"saved": view["saved"], "status": view["status"]}


@app.post("/api/settings")
def api_settings_save(payload: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    base_url = payload.get("base_url")
    model = payload.get("model")
    api_key = payload.get("api_key")
    if not isinstance(base_url, str) or not isinstance(model, str):
        raise HTTPException(status_code=422, detail="base_url 与 model 必须是字符串")
    if api_key is not None and not isinstance(api_key, str):
        raise HTTPException(status_code=422, detail="api_key 必须是字符串")
    try:
        saved = save_settings(base_url, model, api_key)
    except SettingsError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"saved": saved, "status": model_status()}


@app.post("/api/settings/probe")
def api_settings_probe() -> dict[str, Any]:
    return probe_saved()


@app.post("/api/settings/clear")
def api_settings_clear() -> dict[str, Any]:
    try:
        info = clear_key()
    except SettingsError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"saved": info, "status": model_status()}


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
