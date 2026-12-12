"""Small SQLite store for confirmed fund_compare comparison cards, with idempotent confirmation."""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class StoreError(RuntimeError):
    """Raised for persistence failures."""


def db_path() -> Path:
    configured = os.getenv("FUND_COMPARE_DB", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path.cwd() / "data" / "fund_compare.db"


def _connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS cards (
            id TEXT PRIMARY KEY,
            case_id TEXT NOT NULL,
            input_sha256 TEXT NOT NULL,
            model_run_id TEXT NOT NULL,
            record_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(case_id, input_sha256)
        )
        """
    )
    return connection


def save_card(record: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Insert once by (case_id, input_sha256); return (record, created)."""
    case_id = record["case_id"]
    input_sha = record["input_sha256"]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _connect() as connection:
        row = connection.execute(
            "SELECT record_json FROM cards WHERE case_id=? AND input_sha256=?",
            (case_id, input_sha),
        ).fetchone()
        if row is not None:
            return json.loads(row["record_json"]), False
        record_id = str(uuid.uuid4())
        stored = dict(record)
        stored["id"] = record_id
        stored["confirmed_at"] = now
        try:
            connection.execute(
                "INSERT INTO cards (id, case_id, input_sha256, model_run_id, "
                "record_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                (
                    record_id,
                    case_id,
                    input_sha,
                    stored["model_run"]["run_id"],
                    json.dumps(stored, ensure_ascii=False, sort_keys=True),
                    now,
                    now,
                ),
            )
        except sqlite3.IntegrityError as exc:
            row = connection.execute(
                "SELECT record_json FROM cards WHERE case_id=? AND input_sha256=?",
                (case_id, input_sha),
            ).fetchone()
            if row is None:
                raise StoreError("并发确认冲突且无法读取已有记录") from exc
            return json.loads(row["record_json"]), False
        return stored, True


def get_by_id(record_id: str) -> dict[str, Any] | None:
    with _connect() as connection:
        row = connection.execute(
            "SELECT record_json FROM cards WHERE id=?", (record_id,)
        ).fetchone()
    return None if row is None else json.loads(row["record_json"])


def get_by_case(case_id: str) -> dict[str, Any] | None:
    with _connect() as connection:
        row = connection.execute(
            "SELECT record_json FROM cards WHERE case_id=? ORDER BY created_at DESC LIMIT 1",
            (case_id,),
        ).fetchone()
    return None if row is None else json.loads(row["record_json"])


def list_by_case(case_id: str) -> list[dict[str, Any]]:
    with _connect() as connection:
        rows = connection.execute(
            "SELECT record_json FROM cards WHERE case_id=? ORDER BY created_at DESC",
            (case_id,),
        ).fetchall()
    return [json.loads(row["record_json"]) for row in rows]


def list_recent(limit: int = 20) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 100))
    with _connect() as connection:
        rows = connection.execute(
            "SELECT record_json FROM cards ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [json.loads(row["record_json"]) for row in rows]


def stats() -> dict[str, int]:
    with _connect() as connection:
        total = connection.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
        cases = connection.execute("SELECT COUNT(DISTINCT case_id) FROM cards").fetchone()[0]
    return {"cards": int(total), "cases": int(cases)}


__all__ = [
    "StoreError",
    "db_path",
    "get_by_case",
    "get_by_id",
    "list_by_case",
    "list_recent",
    "save_card",
    "stats",
]
