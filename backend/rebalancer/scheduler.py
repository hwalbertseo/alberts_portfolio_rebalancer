from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any, Dict, Optional

from tradier_connector.connector import TradierConnector

from .engine import RebalanceEngine
from .storage import RebalancerStore


class RebalancerService:
    def __init__(self, store: RebalancerStore, connector: Optional[TradierConnector] = None):
        self.store = store
        self.connector = connector or TradierConnector()
        self.engine = RebalanceEngine(store=store, connector=self.connector)
        self.task: Optional[asyncio.Task[Any]] = None
        self.last_loop_error: Optional[str] = None
        self.started_at: Optional[str] = None

    def is_running(self) -> bool:
        return self.task is not None and not self.task.done()

    def start(self) -> None:
        if self.is_running():
            return
        self.started_at = dt.datetime.now(dt.timezone.utc).isoformat()
        try:
            self.engine.reconcile_broker_orders_on_startup()
        except Exception as exc:
            self.last_loop_error = f"startup reconciliation {type(exc).__name__}: {exc}"
        self.task = asyncio.create_task(self._loop(), name="stonks-rebalancer-service")

    async def stop(self) -> None:
        if not self.task:
            return
        self.task.cancel()
        try:
            await self.task
        except asyncio.CancelledError:
            pass
        finally:
            self.task = None

    async def _loop(self) -> None:
        while True:
            try:
                config = self.store.get_config()
                if config.get("bot_enabled", True):
                    allow_background_live = bool(
                        config.get("trading_enabled", False)
                        and not config.get("dry_run", True)
                    )

                    await asyncio.to_thread(
                        self.engine.run,
                        "scheduled",
                        None,
                        False,
                        allow_background_live,
                    )
                minutes = int(config.get("evaluation_interval_minutes") or 60)
                await asyncio.sleep(max(5 * 60, minutes * 60))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_loop_error = f"{type(exc).__name__}: {exc}"
                await asyncio.sleep(15 * 60)

    def status(self) -> Dict[str, Any]:
        config = self.store.get_config()
        latest = self.store.latest_run()
        return {
            "running": self.is_running(),
            "started_at": self.started_at,
            "last_loop_error": self.last_loop_error,
            "config": config,
            "latest_run": latest,
            "pending_buys": self.store.list_pending_buys(include_done=False, limit=50),
            "pending_sells": self.store.list_pending_sells(include_done=False, limit=50),
            "state": self.store.state_snapshot(),
            "equity_curve": self.store.equity_curve(limit=1000),
        }
