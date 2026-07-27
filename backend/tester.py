"""Compatibility facade for the new research backtester.

The old tester.py mixed strategy selection, historical data construction, and
measurement.  This replacement keeps the filename but delegates to the clean
engine in backend/backtester/.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any, Dict, Optional

from backtester.config import BACKTEST_DB_PATH
from backtester.engine import BacktestEngine, BacktestRequest, CostModel, ValidationProtocol
from backtester.storage import ResearchBacktestDB


def run_research_backtest(payload: Dict[str, Any]) -> Dict[str, Any]:
    cost = payload.get("cost_model") or payload.get("costModel") or {}
    validation = payload.get("validation") or {}
    request = BacktestRequest(
        symbols=payload.get("symbols") or ["SPY", "QQQ", "IWM"],
        strategy_name=payload.get("strategy_name") or payload.get("strategyName") or "momentum_top_n",
        strategy_params=payload.get("strategy_params") or payload.get("strategyParams") or {},
        start_date=payload.get("start_date") or payload.get("startDate") or "2018-01-01",
        end_date=payload.get("end_date") or payload.get("endDate") or dt.date.today().isoformat(),
        benchmark_symbol=payload.get("benchmark_symbol") or payload.get("benchmarkSymbol") or "SPY",
        initial_capital=float(payload.get("initial_capital") or payload.get("initialCapital") or 100000),
        rebalance_frequency=payload.get("rebalance_frequency") or payload.get("rebalanceFrequency") or "monthly",
        data_source=payload.get("data_source") or payload.get("dataSource") or "fmp",
        calls_per_minute=int(payload.get("calls_per_minute") or payload.get("callsPerMinute") or 120),
        max_gross_exposure=float(payload.get("max_gross_exposure") or payload.get("maxGrossExposure") or 1.0),
        warmup_days=payload.get("warmup_days") or payload.get("warmupDays"),
        cost_model=CostModel(
            commission_per_order=float(cost.get("commission_per_order") or cost.get("commissionPerOrder") or 0.0),
            slippage_bps=float(cost.get("slippage_bps") or cost.get("slippageBps") or 2.0),
            spread_bps=float(cost.get("spread_bps") or cost.get("spreadBps") or 1.0),
        ),
        validation=ValidationProtocol(
            train_start=validation.get("train_start") or validation.get("trainStart"),
            train_end=validation.get("train_end") or validation.get("trainEnd"),
            test_start=validation.get("test_start") or validation.get("testStart"),
            test_end=validation.get("test_end") or validation.get("testEnd"),
            holdout_locked=bool(validation.get("holdout_locked", validation.get("holdoutLocked", True))),
        ),
        notes=payload.get("notes") or "",
    )
    db = ResearchBacktestDB(BACKTEST_DB_PATH)
    try:
        return BacktestEngine(db).run(request)
    finally:
        db.close()


def load_latest_backtest_outputs(output_dir: str | Path = "data/backtester/latest") -> Dict[str, Any]:
    db = ResearchBacktestDB(BACKTEST_DB_PATH)
    try:
        run = db.latest_run()
        return run.get("result") if run and run.get("result") else {"meta": None, "detail": [], "errors": []}
    finally:
        db.close()


def clear_saved_backtest_results(*_: Any, **__: Any) -> Dict[str, Any]:
    db = ResearchBacktestDB(BACKTEST_DB_PATH)
    try:
        deleted = db.clear_runs()
        return {"ok": True, "deletedRuns": deleted}
    finally:
        db.close()


def run_backtest_for_latest_scan(*_: Any, **__: Any) -> Dict[str, Any]:
    raise RuntimeError(
        "Scanner-based backtests were removed. Use POST /api/backtester/run or tester.run_research_backtest(payload)."
    )
