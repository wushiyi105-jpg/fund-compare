"""Bring-your-own-key settings for the runtime model, stored locally and masked."""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
from typing import Any

from fund_compare.domain.model import (
    ModelConfigError,
    ModelTransportError,
    chat_json,
    model_status,
)
from fund_compare.domain.store import StoreError, db_path


class SettingsError(ValueError):
    """Raised when saved AI settings cannot be read or are invalid."""


def _secret_path():
    from pathlib import Path

    configured = os.getenv("FUND_COMPARE_KEY_FILE", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.cwd() / "model.key"


def _secret() -> bytes:
    env = os.getenv("FUND_COMPARE_SECRET", "").strip()
    if env:
        return hashlib.sha256(env.encode("utf-8")).digest()
    path = _secret_path()
    if path.exists():
        return hashlib.sha256(path.read_bytes()).digest()
    path.parent.mkdir(parents=True, exist_ok=True)
    material = secrets.token_bytes(32)
    path.write_bytes(material)
    return hashlib.sha256(material).digest()


def _keystream(secret: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(
            hashlib.sha256(secret + nonce + counter.to_bytes(4, "big")).digest()
        )
        counter += 1
    return bytes(out[:length])


def seal(value: str) -> str:
    raw = value.encode("utf-8")
    nonce = secrets.token_bytes(16)
    stream = _keystream(_secret(), nonce, len(raw))
    cipher = bytes(a ^ b for a, b in zip(raw, stream, strict=False))
    return "v1:" + nonce.hex() + ":" + cipher.hex()


def unseal(token: str) -> str:
    parts = token.split(":")
    if len(parts) != 3 or parts[0] != "v1":
        raise SettingsError("密钥封装格式无效")
    try:
        nonce = bytes.fromhex(parts[1])
        cipher = bytes.fromhex(parts[2])
    except ValueError as exc:
        raise SettingsError("密钥封装格式无效") from exc
    stream = _keystream(_secret(), nonce, len(cipher))
    return bytes(a ^ b for a, b in zip(cipher, stream, strict=False)).decode("utf-8")


def _connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            base_url TEXT NOT NULL,
            model TEXT NOT NULL,
            api_key_sealed TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    return connection


def mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 4:
        return "••••"
    return "••••" + key[-4:]


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_settings() -> dict[str, Any] | None:
    with _connect() as connection:
        row = connection.execute("SELECT * FROM ai_settings WHERE id=1").fetchone()
    if row is None:
        return None
    try:
        key = unseal(row["api_key_sealed"]) if row["api_key_sealed"] else ""
    except SettingsError:
        key = ""
    return {
        "base_url": row["base_url"],
        "model": row["model"],
        "api_key_masked": mask_key(key),
        "api_key": key,
        "updated_at": row["updated_at"],
    }


def save_settings(base_url: str, model: str, api_key: str | None) -> dict[str, Any]:
    base_url = (base_url or "").strip()
    model = (model or "").strip()
    if not base_url.startswith(("http://", "https://")):
        raise SettingsError("地址必须是 http(s) 开头")
    if not model:
        raise SettingsError("模型名不能为空")
    existing = load_settings()
    if api_key is None:
        keep = existing["api_key"] if existing else ""
    else:
        keep = api_key.strip()
    with _connect() as connection:
        connection.execute(
            "INSERT INTO ai_settings (id, base_url, model, api_key_sealed, updated_at) "
            "VALUES (1,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET base_url=excluded.base_url, "
            "model=excluded.model, api_key_sealed=excluded.api_key_sealed, "
            "updated_at=excluded.updated_at",
            (base_url, model, seal(keep) if keep else "", _now()),
        )
    apply_env(overwrite=True)
    return {
        "base_url": base_url,
        "model": model,
        "api_key_masked": mask_key(keep),
        "has_key": bool(keep),
    }


def clear_key() -> dict[str, Any]:
    existing = load_settings()
    if existing is None:
        raise SettingsError("尚未保存模型配置")
    save_settings(existing["base_url"], existing["model"], "")
    return {"api_key_masked": "", "has_key": False}


def delete_settings() -> None:
    with _connect() as connection:
        connection.execute("DELETE FROM ai_settings WHERE id=1")


def apply_env(overwrite: bool = False) -> bool:
    """Copy saved settings into environment variables so the model client can use them."""
    try:
        saved = load_settings()
    except (StoreError, SettingsError):
        return False
    if saved is None:
        return False
    pairs = {
        "LLM_BASE_URL": saved["base_url"],
        "LLM_MODEL": saved["model"],
        "LLM_API_KEY": saved["api_key"],
    }
    changed = False
    for name, value in pairs.items():
        if not value:
            continue
        if overwrite or not os.getenv(name, "").strip():
            os.environ[name] = value
            changed = True
    return changed


def settings_view() -> dict[str, Any]:
    saved = load_settings()
    status = model_status()
    return {
        "saved": None
        if saved is None
        else {
            "base_url": saved["base_url"],
            "model": saved["model"],
            "api_key_masked": saved["api_key_masked"],
            "updated_at": saved["updated_at"],
        },
        "status": status,
    }


def probe_saved() -> dict[str, Any]:
    apply_env(overwrite=True)
    try:
        chat_json(
            [
                {"role": "system", "content": "只输出 JSON。"},
                {"role": "user", "content": '返回 {"ok": true}。'},
            ]
        )
    except (ModelConfigError, ModelTransportError, StoreError) as exc:
        return {"ok": False, "reason": str(exc)}
    return {"ok": True, "model": model_status().get("model")}


__all__ = [
    "SettingsError",
    "apply_env",
    "clear_key",
    "delete_settings",
    "load_settings",
    "mask_key",
    "probe_saved",
    "save_settings",
    "settings_view",
]
