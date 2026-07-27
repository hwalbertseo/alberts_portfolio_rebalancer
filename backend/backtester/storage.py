from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .config import BACKTEST_DB_PATH


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str, allow_nan=False)


def loads(value: Optional[str]) -> Any:
    if value is None:
        return None
    return json.loads(value)


class ResearchBacktestDB:
    """SQLite persistence for price data, PIT fundamentals, API cache and runs."""

    def __init__(self, path: str | Path = BACKTEST_DB_PATH) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # FastAPI may run expensive backtests in a worker thread.  Keeping
        # check_same_thread=False prevents accidental cross-thread crashes, while
        # routes should still create/use/close each DB object inside the same
        # worker whenever possible.
        self.conn = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout=30000;")
        self.init_schema()

    def close(self) -> None:
        self.conn.close()

    def init_schema(self) -> None:
        with self.conn:
            self.conn.execute("PRAGMA journal_mode=WAL;")
            self.conn.execute("PRAGMA synchronous=NORMAL;")
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS price_daily (
                    symbol TEXT NOT NULL,
                    date TEXT NOT NULL,
                    open REAL,
                    high REAL,
                    low REAL,
                    close REAL,
                    adj_close REAL NOT NULL,
                    volume REAL,
                    source TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY(symbol, date, source)
                )
                """
            )
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS fundamentals_periodic (
                    symbol TEXT NOT NULL,
                    period_end TEXT NOT NULL,
                    accepted_date TEXT,
                    available_date TEXT NOT NULL,
                    source TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY(symbol, period_end, available_date, source)
                )
                """
            )
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS api_cache (
                    cache_key TEXT PRIMARY KEY,
                    path TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL
                )
                """
            )
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS backtest_runs (
                    run_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    strategy_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    result_json TEXT,
                    error TEXT
                )
                """
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_price_symbol_date ON price_daily(symbol, date)"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_created_at ON backtest_runs(created_at DESC)"
            )

    def insert_prices(self, rows: Iterable[Dict[str, Any]], source: str) -> int:
        now = utc_now_iso()
        prepared = []
        for row in rows:
            symbol = str(row.get("symbol") or "").upper().strip()
            date = str(row.get("date") or "")[:10]
            adj_close = row.get("adj_close")
            if not symbol or not date or adj_close is None:
                continue
            prepared.append(
                (
                    symbol,
                    date,
                    row.get("open"),
                    row.get("high"),
                    row.get("low"),
                    row.get("close"),
                    adj_close,
                    row.get("volume"),
                    source,
                    now,
                )
            )
        if not prepared:
            return 0
        with self.conn:
            self.conn.executemany(
                """
                INSERT OR REPLACE INTO price_daily(
                    symbol, date, open, high, low, close, adj_close, volume, source, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                prepared,
            )
        return len(prepared)

    def load_prices(self, symbols: List[str], start: str, end: str, source: str) -> List[Dict[str, Any]]:
        if not symbols:
            return []
        clean = [s.upper().strip() for s in symbols if s.strip()]
        placeholders = ",".join("?" for _ in clean)
        rows = self.conn.execute(
            f"""
            SELECT * FROM price_daily
            WHERE source = ? AND symbol IN ({placeholders}) AND date >= ? AND date <= ?
            ORDER BY date ASC, symbol ASC
            """,
            [source, *clean, start, end],
        ).fetchall()
        return [dict(r) for r in rows]

    def price_coverage(self, symbol: str, start: str, end: str, source: str) -> Dict[str, Any]:
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS n, MIN(date) AS min_date, MAX(date) AS max_date, MAX(fetched_at) AS fetched_at
            FROM price_daily
            WHERE symbol = ? AND source = ? AND date >= ? AND date <= ?
            """,
            (symbol.upper().strip(), source, start, end),
        ).fetchone()
        return dict(row) if row else {"n": 0}

    def get_api_cache(self, cache_key: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM api_cache WHERE cache_key = ?", (cache_key,)).fetchone()
        if not row:
            return None
        out = dict(row)
        out["payload"] = loads(out.pop("payload_json"))
        out["params"] = loads(out.pop("params_json"))
        return out

    def set_api_cache(self, cache_key: str, path: str, params: Dict[str, Any], payload: Any) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO api_cache(cache_key, path, params_json, payload_json, fetched_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (cache_key, path, dumps(params), dumps(payload), utc_now_iso()),
            )

    def create_run(self, run_id: str, strategy_name: str, request: Dict[str, Any]) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO backtest_runs(run_id, created_at, strategy_name, status, request_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, utc_now_iso(), strategy_name, "running", dumps(request)),
            )

    def finish_run(self, run_id: str, result: Dict[str, Any]) -> None:
        with self.conn:
            self.conn.execute(
                """
                UPDATE backtest_runs
                SET status = 'done', result_json = ?, error = NULL
                WHERE run_id = ?
                """,
                (dumps(result), run_id),
            )

    def fail_run(self, run_id: str, error: str) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE backtest_runs SET status = 'error', error = ? WHERE run_id = ?",
                (error, run_id),
            )

    def list_runs(self, limit: int = 30) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT run_id, created_at, strategy_name, status, request_json, error
            FROM backtest_runs
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (max(1, min(200, int(limit))),),
        ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["request"] = loads(item.pop("request_json"))
            out.append(item)
        return out

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM backtest_runs WHERE run_id = ?", (run_id,)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["request"] = loads(item.pop("request_json"))
        item["result"] = loads(item.pop("result_json")) if item.get("result_json") else None
        return item

    def latest_run(self) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT run_id FROM backtest_runs ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        return self.get_run(row["run_id"]) if row else None

    def clear_runs(self) -> int:
        with self.conn:
            count = self.conn.execute("SELECT COUNT(*) AS n FROM backtest_runs").fetchone()["n"]
            self.conn.execute("DELETE FROM backtest_runs")
        return int(count)
