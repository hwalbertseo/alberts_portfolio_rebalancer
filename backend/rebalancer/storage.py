from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

DB_PATH = Path("data/rebalancer/rebalancer.sqlite")

# Strategy defaults are intentionally near the top and mirror rebalancing_bot_spec.md.
DEFAULT_REBALANCER_CONFIG: Dict[str, Any] = {
    "bot_enabled": True,
    "trading_enabled": False,
    "dry_run": True,
    "phase": "phase0",  # phase0 | build | steady
    "target_weights": {"QQQ": 0.30, "VXUS": 0.14, "GOVT": 0.14, "GLDM": 0.17},
    "play_target": 0.15,
    "cash_floor": 0.10,
    "abs_band": 0.05,
    "rel_band": 0.25,
    "qqq_upper_trigger": 0.40,
    "qqq_upper_destination": 0.35,
    "rebalance_cadence": "monthly",
    "settled_cash_only": True,
    "phase0_mode": "monitor",  # monitor | light_derisk | hold
    "phase0_derisk_sell_dollars": 1250.0,
    "phase0_derisk_split": {"GOVT": 0.50, "GLDM": 0.50},
    "min_order_dollars": 5.0,
    "min_cash_buffer_dollars": 2.0,
    "evaluation_interval_minutes": 15,
    "scheduled_only_first_trading_day": True,
    # Operational behavior: when false, the bot will submit live orders whenever
    # a live scheduled/manual run is due, even outside the local RTH window.  The
    # broker may queue or reject those orders, but the attempt is visible in the
    # run log instead of being silently converted into a dry-run.
    "enforce_market_order_window": False,
    # Prefer broker-side dollar/notional orders.  This matches the Tradier UI
    # workflow where the owner enters cash dollars rather than a share count.
    # The public API docs still emphasize quantity, so the engine previews these
    # field names first and falls back safely if Tradier rejects them.
    "prefer_dollar_based_orders": True,
    "dollar_based_order_sides": ["buy", "sell"],
    "dollar_order_amount_fields": ["amount", "dollar_amount", "notional", "cash_amount", "value"],
    "preview_orders_before_submit": True,
    # GLDM rejected both notional buys and decimal share quantities in live
    # Tradier previews, so treat it as whole-share-only while still allowing
    # notional/fractional paths for tickers where the broker accepts them.
    "whole_share_only_symbols": ["GLDM"],
    "allow_fractional_quantities": True,
    # When the owner manually changes play holdings/cash, the next background
    # check may evaluate bands immediately instead of waiting for month-end.
    "portfolio_change_triggers_rebalance": True,
    "portfolio_change_min_dollars": 25.0,
    "portfolio_change_min_pct": 0.0025,
    "suppress_change_trigger_while_orders_pending": True,
    # Hard safety lock: when any sell/settlement workflow is open, do not start
    # a fresh core rebalance. Only reconcile existing sells and execute due buys.
    "block_new_rebalance_while_workflow_pending": True,
    # Startup recovery first reconciles pending rows by stored order ID, then
    # scans tagged current-session orders only as orphan backstop.
    "reconcile_broker_orders_on_startup": True,
    "order_tag_prefix": "stonks-rebalancer",
    "use_tradier_calendar_for_settlement": True,
    # Gamma is the net-of-cost trade gate multiplier. Keep this visible because
    # it is a strategy parameter, not an operational safety toggle. A trade must
    # clear max(min_net_trade_benefit_dollars, gamma * estimated_trade_cost).
    "gamma": 0.7,
    # Informational only: this does not block sells. It adds warnings when a
    # planned sell appears below average cost so the owner can see, explicitly,
    # that the bot is not anchoring on breakeven/disposition effect.
    "warn_on_loss_sells": True,
    "loss_warning_threshold_dollars": 0.0,
    # Market orders during RTH should fill or terminally reject quickly. If an
    # order stays open/pending beyond this, the bot tries to cancel/lock cleanup.
    "pending_sell_timeout_minutes": 60,
    # Sell-funded buys are only released after actual sell-fill reconciliation.
    "sell_fill_poll_seconds": 20,
    "sell_fill_poll_interval_seconds": 2,
    # The rebalancer ignores cost basis. This is only a friction gate: avoid
    # tiny corrective trades whose estimated cost dominates the drift correction.
    "trade_cost_bps": 2.0,
    "min_net_trade_benefit_dollars": 0.0,
}


class RebalancerStore:
    def __init__(self, path: Path | str = DB_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rebalancer_config (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rebalancer_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL UNIQUE,
                    trigger TEXT NOT NULL,
                    dry_run INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_buys (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    dollars REAL NOT NULL,
                    reason TEXT,
                    source_run_id TEXT,
                    settlement_date TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    executed_run_id TEXT,
                    execution_payload_json TEXT,
                    source_sell_id INTEGER,
                    source_sell_order_id TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_sells (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    dollars REAL NOT NULL,
                    quantity REAL NOT NULL,
                    reason TEXT,
                    source_run_id TEXT NOT NULL,
                    tradier_order_id TEXT,
                    settlement_date TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    executed_run_id TEXT,
                    planned_buys_json TEXT NOT NULL,
                    last_status TEXT,
                    recorded_filled_quantity REAL NOT NULL DEFAULT 0,
                    recorded_filled_dollars REAL NOT NULL DEFAULT 0,
                    execution_payload_json TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rebalancer_state (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rebalancer_equity_curve (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    total_account_value REAL NOT NULL,
                    core_value REAL,
                    play_value REAL,
                    total_cash REAL,
                    source_run_id TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._ensure_columns(
                conn,
                "pending_buys",
                {
                    "source_sell_id": "INTEGER",
                    "source_sell_order_id": "TEXT",
                },
            )
            self._ensure_columns(
                conn,
                "pending_sells",
                {
                    "executed_run_id": "TEXT",
                    "planned_buys_json": "TEXT NOT NULL DEFAULT '[]'",
                    "last_status": "TEXT",
                    "recorded_filled_quantity": "REAL NOT NULL DEFAULT 0",
                    "recorded_filled_dollars": "REAL NOT NULL DEFAULT 0",
                    "execution_payload_json": "TEXT",
                    "workflow_tag": "TEXT",
                    "submitted_at": "TEXT",
                    "cancel_attempted_at": "TEXT",
                },
            )

    @staticmethod
    def _ensure_columns(conn: sqlite3.Connection, table: str, columns: Dict[str, str]) -> None:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, ddl in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    @staticmethod
    def _now() -> str:
        return dt.datetime.now(dt.timezone.utc).isoformat()

    def get_config(self) -> Dict[str, Any]:
        config = json.loads(json.dumps(DEFAULT_REBALANCER_CONFIG))
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value_json FROM rebalancer_config").fetchall()
        for row in rows:
            try:
                config[row["key"]] = json.loads(row["value_json"])
            except Exception:
                continue
        return normalize_config(config)

    def save_config(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        base = self.get_config()
        cleaned = clean_config_patch(patch or {}, base)
        now = self._now()
        with self._connect() as conn:
            for key, value in cleaned.items():
                conn.execute(
                    """
                    INSERT INTO rebalancer_config(key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                      value_json = excluded.value_json,
                      updated_at = excluded.updated_at
                    """,
                    (key, json.dumps(value, ensure_ascii=False), now),
                )
        return self.get_config()

    def record_run(self, run: Dict[str, Any]) -> Dict[str, Any]:
        now = self._now()
        started_at = run.get("started_at") or now
        finished_at = run.get("finished_at") or now
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO rebalancer_runs(run_id, trigger, dry_run, status, message, started_at, finished_at, payload_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run["run_id"],
                    run.get("trigger", "manual"),
                    1 if run.get("dry_run") else 0,
                    run.get("status", "unknown"),
                    run.get("message"),
                    started_at,
                    finished_at,
                    json.dumps(run, ensure_ascii=False),
                ),
            )
        return run

    def list_runs(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json FROM rebalancer_runs
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for row in rows:
            try:
                out.append(json.loads(row["payload_json"]))
            except Exception:
                continue
        return out

    def latest_run(self) -> Optional[Dict[str, Any]]:
        runs = self.list_runs(limit=1)
        return runs[0] if runs else None

    def create_pending_buys(self, orders: List[Dict[str, Any]], source_run_id: str, settlement_date: str) -> None:
        now = self._now()
        with self._connect() as conn:
            for order in orders:
                dollars = float(order.get("dollars") or 0)
                symbol = str(order.get("symbol") or "").upper().strip()
                if not symbol or dollars <= 0:
                    continue
                conn.execute(
                    """
                    INSERT INTO pending_buys(
                        symbol, dollars, reason, source_run_id, settlement_date, status,
                        created_at, updated_at, source_sell_id, source_sell_order_id
                    )
                    VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)
                    """,
                    (
                        symbol,
                        dollars,
                        order.get("reason"),
                        source_run_id,
                        settlement_date,
                        now,
                        now,
                        order.get("source_sell_id"),
                        order.get("source_sell_order_id"),
                    ),
                )

    def list_pending_buys(self, include_done: bool = False, limit: int = 100) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM pending_buys"
        params: list[Any] = []
        if not include_done:
            sql += " WHERE status = 'pending'"
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def due_pending_buys(self, as_of_date: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM pending_buys
                WHERE status = 'pending' AND settlement_date <= ?
                ORDER BY id ASC
                """,
                (as_of_date,),
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_pending_done(self, pending_id: int, executed_run_id: str, payload: Dict[str, Any]) -> None:
        now = self._now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE pending_buys
                SET status = 'done', updated_at = ?, executed_run_id = ?, execution_payload_json = ?
                WHERE id = ?
                """,
                (now, executed_run_id, json.dumps(payload, ensure_ascii=False), int(pending_id)),
            )

    def mark_pending_cancelled(self, pending_id: int, payload: Dict[str, Any]) -> None:
        now = self._now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE pending_buys
                SET status = 'cancelled', updated_at = ?, execution_payload_json = ?
                WHERE id = ?
                """,
                (now, json.dumps(payload, ensure_ascii=False), int(pending_id)),
            )

    def create_pending_sells(self, sells: List[Dict[str, Any]]) -> None:
        now = self._now()
        with self._connect() as conn:
            for sell in sells:
                symbol = str(sell.get("symbol") or "").upper().strip()
                dollars = float(sell.get("dollars") or 0)
                quantity = float(sell.get("quantity") or 0)
                source_run_id = str(sell.get("source_run_id") or "").strip()
                if not symbol or dollars <= 0 or quantity <= 0 or not source_run_id:
                    continue
                conn.execute(
                    """
                    INSERT INTO pending_sells(
                        symbol, dollars, quantity, reason, source_run_id, tradier_order_id,
                        settlement_date, status, created_at, updated_at, planned_buys_json,
                        last_status, recorded_filled_quantity, recorded_filled_dollars,
                        execution_payload_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        symbol,
                        dollars,
                        quantity,
                        sell.get("reason"),
                        source_run_id,
                        sell.get("tradier_order_id"),
                        sell.get("settlement_date"),
                        now,
                        now,
                        json.dumps(sell.get("planned_buys") or [], ensure_ascii=False),
                        sell.get("last_status"),
                        float(sell.get("recorded_filled_quantity") or 0),
                        float(sell.get("recorded_filled_dollars") or 0),
                        json.dumps(sell.get("payload") or {}, ensure_ascii=False),
                    ),
                )

    def create_pending_sell_intent(self, sell: Dict[str, Any]) -> Optional[int]:
        """Persist a sell workflow before submitting the broker order.

        This closes the dangerous crash window: if the process dies during order
        submission, the DB still contains the workflow tag and planned buys.
        Startup recovery can then match the tag against broker-side orders.
        """
        now = self._now()
        symbol = str(sell.get("symbol") or "").upper().strip()
        dollars = float(sell.get("dollars") or 0)
        quantity = float(sell.get("quantity") or 0)
        source_run_id = str(sell.get("source_run_id") or "").strip()
        if not symbol or dollars <= 0 or quantity <= 0 or not source_run_id:
            return None
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO pending_sells(
                    symbol, dollars, quantity, reason, source_run_id, tradier_order_id,
                    settlement_date, status, created_at, updated_at, planned_buys_json,
                    last_status, recorded_filled_quantity, recorded_filled_dollars,
                    execution_payload_json, workflow_tag, submitted_at, cancel_attempted_at
                )
                VALUES (?, ?, ?, ?, ?, NULL, ?, 'intent', ?, ?, ?, NULL, 0, 0, ?, ?, NULL, NULL)
                """,
                (
                    symbol,
                    dollars,
                    quantity,
                    sell.get("reason"),
                    source_run_id,
                    sell.get("settlement_date"),
                    now,
                    now,
                    json.dumps(sell.get("planned_buys") or [], ensure_ascii=False),
                    json.dumps(sell.get("payload") or {}, ensure_ascii=False),
                    sell.get("workflow_tag"),
                ),
            )
            return int(cur.lastrowid)

    def find_pending_sell(self, *, order_id: Optional[str] = None, workflow_tag: Optional[str] = None) -> Optional[Dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if order_id:
            clauses.append("tradier_order_id = ?")
            params.append(str(order_id))
        if workflow_tag:
            clauses.append("workflow_tag = ?")
            params.append(str(workflow_tag))
        if not clauses:
            return None
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT * FROM pending_sells WHERE {' OR '.join(clauses)} ORDER BY id DESC LIMIT 1",
                params,
            ).fetchone()
        return self._decode_pending_sell(dict(row)) if row else None

    def active_workflow_count(self) -> int:
        with self._connect() as conn:
            row1 = conn.execute("SELECT COUNT(*) AS n FROM pending_buys WHERE status = 'pending'").fetchone()
            row2 = conn.execute("SELECT COUNT(*) AS n FROM pending_sells WHERE status IN ('intent', 'pending')").fetchone()
        return int(row1["n"] or 0) + int(row2["n"] or 0)

    def list_pending_sells(self, include_done: bool = False, limit: int = 100) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM pending_sells"
        params: list[Any] = []
        if not include_done:
            sql += " WHERE status IN ('intent', 'pending')"
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._decode_pending_sell(dict(row)) for row in rows]

    def pending_sells_for_reconciliation(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM pending_sells
                WHERE status IN ('intent', 'pending')
                ORDER BY id ASC
                """
            ).fetchall()
        return [self._decode_pending_sell(dict(row)) for row in rows]

    def update_pending_sell(self, sell_id: int, patch: Dict[str, Any]) -> None:
        allowed = {
            "status",
            "executed_run_id",
            "last_status",
            "recorded_filled_quantity",
            "recorded_filled_dollars",
            "execution_payload_json",
            "tradier_order_id",
            "workflow_tag",
            "submitted_at",
            "cancel_attempted_at",
        }
        fields: list[str] = []
        values: list[Any] = []
        for key, value in patch.items():
            if key not in allowed:
                continue
            fields.append(f"{key} = ?")
            if key == "execution_payload_json" and not isinstance(value, str):
                value = json.dumps(value, ensure_ascii=False)
            values.append(value)
        if not fields:
            return
        fields.append("updated_at = ?")
        values.append(self._now())
        values.append(int(sell_id))
        with self._connect() as conn:
            conn.execute(
                f"UPDATE pending_sells SET {', '.join(fields)} WHERE id = ?",
                values,
            )

    @staticmethod
    def _decode_pending_sell(row: Dict[str, Any]) -> Dict[str, Any]:
        try:
            row["planned_buys"] = json.loads(row.get("planned_buys_json") or "[]")
        except Exception:
            row["planned_buys"] = []
        return row

    def get_state(self, key: str, default: Any = None) -> Any:
        with self._connect() as conn:
            row = conn.execute("SELECT value_json FROM rebalancer_state WHERE key = ?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value_json"])
        except Exception:
            return default

    def set_state(self, key: str, value: Any) -> None:
        now = self._now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO rebalancer_state(key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                  value_json = excluded.value_json,
                  updated_at = excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), now),
            )

    def delete_state(self, key: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM rebalancer_state WHERE key = ?", (key,))

    def record_equity_snapshot(self, snapshot: Dict[str, Any], source_run_id: Optional[str] = None) -> None:
        if not snapshot:
            return
        timestamp = str(snapshot.get("timestamp") or self._now())
        total_account_value = _float(snapshot.get("total_account_value"), 0.0, 0.0, None)
        if total_account_value <= 0:
            return
        balances = snapshot.get("balances") or {}
        now = self._now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO rebalancer_equity_curve(
                    timestamp, total_account_value, core_value, play_value,
                    total_cash, source_run_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    timestamp,
                    total_account_value,
                    _float(snapshot.get("core_value"), 0.0, 0.0, None),
                    _float(snapshot.get("play_value"), 0.0, 0.0, None),
                    _float(balances.get("total_cash"), 0.0, 0.0, None),
                    source_run_id,
                    now,
                ),
            )

    def equity_curve(self, limit: int = 1000) -> Dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT timestamp, total_account_value, core_value, play_value, total_cash, source_run_id
                FROM rebalancer_equity_curve
                ORDER BY id ASC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        raw = [dict(row) for row in rows]
        if not raw:
            return {"baseline": None, "points": [], "latest": None}
        baseline = {
            "timestamp": raw[0]["timestamp"],
            "total_account_value": float(raw[0]["total_account_value"] or 0.0),
        }
        base_value = max(float(baseline["total_account_value"] or 0.0), 1e-9)
        points: List[Dict[str, Any]] = []
        for row in raw:
            tav = float(row.get("total_account_value") or 0.0)
            points.append(
                {
                    "timestamp": row.get("timestamp"),
                    "total_account_value": round(tav, 2),
                    "pnl_dollars": round(tav - base_value, 2),
                    "pnl_pct": round((tav / base_value) - 1.0, 6),
                    "core_value": round(float(row.get("core_value") or 0.0), 2),
                    "play_value": round(float(row.get("play_value") or 0.0), 2),
                    "total_cash": round(float(row.get("total_cash") or 0.0), 2),
                    "source_run_id": row.get("source_run_id"),
                }
            )
        return {"baseline": baseline, "points": points, "latest": points[-1] if points else None}

    def state_snapshot(self) -> Dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value_json, updated_at FROM rebalancer_state").fetchall()
        out: Dict[str, Any] = {}
        for row in rows:
            try:
                out[row["key"]] = {"value": json.loads(row["value_json"]), "updated_at": row["updated_at"]}
            except Exception:
                out[row["key"]] = {"value": None, "updated_at": row["updated_at"]}
        return out


def _float(value: Any, default: float, lo: float | None = None, hi: float | None = None) -> float:
    try:
        out = float(value)
    except Exception:
        out = default
    if lo is not None:
        out = max(lo, out)
    if hi is not None:
        out = min(hi, out)
    return out


def _bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def normalize_config(config: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(DEFAULT_REBALANCER_CONFIG)
    out.update(config or {})

    targets = out.get("target_weights") or DEFAULT_REBALANCER_CONFIG["target_weights"]
    clean_targets: Dict[str, float] = {}
    for symbol, weight in dict(targets).items():
        symbol = str(symbol).upper().strip()
        if symbol:
            clean_targets[symbol] = _float(weight, 0.0, 0.0, 1.0)
    for symbol, weight in DEFAULT_REBALANCER_CONFIG["target_weights"].items():
        clean_targets.setdefault(symbol, float(weight))
    out["target_weights"] = clean_targets

    out["phase"] = str(out.get("phase") or "phase0").strip().lower()
    if out["phase"] not in {"phase0", "build", "steady"}:
        out["phase"] = "phase0"

    out["phase0_mode"] = str(out.get("phase0_mode") or "monitor").strip().lower()
    if out["phase0_mode"] not in {"monitor", "light_derisk", "hold"}:
        out["phase0_mode"] = "monitor"

    out["rebalance_cadence"] = str(out.get("rebalance_cadence") or "monthly").strip().lower()
    if out["rebalance_cadence"] != "monthly":
        out["rebalance_cadence"] = "monthly"

    for key in ["cash_floor", "abs_band", "rel_band", "qqq_upper_trigger", "qqq_upper_destination", "play_target", "portfolio_change_min_pct"]:
        out[key] = _float(out.get(key), float(DEFAULT_REBALANCER_CONFIG[key]), 0.0, 1.0)

    for key, default in [
        ("phase0_derisk_sell_dollars", 1250.0),
        ("min_order_dollars", 5.0),
        ("min_cash_buffer_dollars", 2.0),
        ("portfolio_change_min_dollars", 25.0),
        ("sell_fill_poll_seconds", 20.0),
        ("sell_fill_poll_interval_seconds", 2.0),
        ("pending_sell_timeout_minutes", 60.0),
        ("trade_cost_bps", 2.0),
        ("gamma", 0.7),
        ("loss_warning_threshold_dollars", 0.0),
        ("min_net_trade_benefit_dollars", 0.0),
    ]:
        out[key] = _float(out.get(key), default, 0.0, None)

    out["evaluation_interval_minutes"] = int(_float(out.get("evaluation_interval_minutes"), 15, 5, 24 * 60))
    out["sell_fill_poll_seconds"] = min(float(out["sell_fill_poll_seconds"]), 120.0)
    out["sell_fill_poll_interval_seconds"] = max(1.0, min(float(out["sell_fill_poll_interval_seconds"]), 30.0))
    out["pending_sell_timeout_minutes"] = min(float(out["pending_sell_timeout_minutes"]), 24 * 60.0)
    out["order_tag_prefix"] = str(out.get("order_tag_prefix") or DEFAULT_REBALANCER_CONFIG["order_tag_prefix"]).strip()[:80]

    for key in [
        "bot_enabled",
        "trading_enabled",
        "dry_run",
        "settled_cash_only",
        "scheduled_only_first_trading_day",
        "enforce_market_order_window",
        "prefer_dollar_based_orders",
        "preview_orders_before_submit",
        "allow_fractional_quantities",
        "portfolio_change_triggers_rebalance",
        "suppress_change_trigger_while_orders_pending",
        "block_new_rebalance_while_workflow_pending",
        "reconcile_broker_orders_on_startup",
        "use_tradier_calendar_for_settlement",
        "warn_on_loss_sells",
    ]:
        out[key] = _bool(out.get(key), bool(DEFAULT_REBALANCER_CONFIG[key]))

    split = out.get("phase0_derisk_split") or DEFAULT_REBALANCER_CONFIG["phase0_derisk_split"]
    clean_split: Dict[str, float] = {}
    total = 0.0
    for symbol, weight in dict(split).items():
        symbol = str(symbol).upper().strip()
        value = _float(weight, 0.0, 0.0, 1.0)
        if symbol and value > 0:
            clean_split[symbol] = value
            total += value
    if total > 0:
        clean_split = {symbol: value / total for symbol, value in clean_split.items()}
    else:
        clean_split = dict(DEFAULT_REBALANCER_CONFIG["phase0_derisk_split"])
    out["phase0_derisk_split"] = clean_split

    return out


def clean_config_patch(patch: Dict[str, Any], base: Dict[str, Any]) -> Dict[str, Any]:
    allowed = set(DEFAULT_REBALANCER_CONFIG)
    merged = dict(base)
    for key, value in patch.items():
        if key in allowed:
            merged[key] = value
    normalized = normalize_config(merged)
    return {key: normalized[key] for key in allowed if key in patch}
