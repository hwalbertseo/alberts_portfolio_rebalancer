"""Small compatibility storage module for the new backtester-first backend.

The old scanner tables are intentionally gone from active use.  This file keeps
settings persistence available without importing scanner code.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict

DB_PATH = Path("data/backtester/app_settings.sqlite")

DEFAULT_APP_SETTINGS: Dict[str, Any] = {
    "defaultSymbols": "SPY,QQQ,IWM",
    "defaultBenchmark": "SPY",
    "defaultStrategy": "momentum_top_n",
    "defaultInitialCapital": 100000,
    "defaultRebalanceFrequency": "monthly",
    "defaultCommissionPerOrder": 0,
    "defaultSlippageBps": 2,
    "defaultSpreadBps": 1,
    "defaultCallsPerMinute": 120,
}


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )


def get_app_settings() -> Dict[str, Any]:
    init_db()
    settings = dict(DEFAULT_APP_SETTINGS)
    with _connect() as conn:
        rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()
    for row in rows:
        try:
            settings[row["key"]] = json.loads(row["value_json"])
        except Exception:
            continue
    return settings


def save_app_settings(patch: Dict[str, Any]) -> Dict[str, Any]:
    init_db()
    allowed = set(DEFAULT_APP_SETTINGS)
    cleaned = {key: value for key, value in (patch or {}).items() if key in allowed}
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    with _connect() as conn:
        for key, value in cleaned.items():
            conn.execute(
                """
                INSERT INTO app_settings(key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                  value_json = excluded.value_json,
                  updated_at = excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), now),
            )
    return get_app_settings()
