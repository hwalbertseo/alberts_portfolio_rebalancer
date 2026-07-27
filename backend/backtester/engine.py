from __future__ import annotations

import datetime as dt
import math
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

import pandas as pd

from .config import (
    DEFAULT_BENCHMARK,
    DEFAULT_COMMISSION_PER_ORDER,
    DEFAULT_DATA_SOURCE,
    DEFAULT_INITIAL_CAPITAL,
    DEFAULT_MAX_GROSS_EXPOSURE,
    DEFAULT_REBALANCE_FREQUENCY,
    DEFAULT_SLIPPAGE_BPS,
    DEFAULT_SPREAD_BPS,
    DEFAULT_WARMUP_DAYS,
)
from .data import DataPortal, DataView
from .event_study import (
    extract_event_symbols,
    run_mega_release_accumulate_down,
    run_mega_release_event_study,
    run_mistaken_ticker_day_before_after,
)
from .metrics import monthly_returns, performance_stats, split_equity
from .storage import ResearchBacktestDB, utc_now_iso
from .strategies import get_strategy


@dataclass
class CostModel:
    commission_per_order: float = DEFAULT_COMMISSION_PER_ORDER
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS
    spread_bps: float = DEFAULT_SPREAD_BPS

    @property
    def proportional_cost(self) -> float:
        return max(0.0, (self.slippage_bps + self.spread_bps) / 10000.0)


@dataclass
class ValidationProtocol:
    train_start: Optional[str] = None
    train_end: Optional[str] = None
    test_start: Optional[str] = None
    test_end: Optional[str] = None
    holdout_locked: bool = True


@dataclass
class BacktestRequest:
    symbols: List[str]
    strategy_name: str = "momentum_top_n"
    strategy_params: Dict[str, Any] = field(default_factory=dict)
    start_date: str = "2018-01-01"
    end_date: str = field(default_factory=lambda: dt.date.today().isoformat())
    benchmark_symbol: str = DEFAULT_BENCHMARK
    initial_capital: float = DEFAULT_INITIAL_CAPITAL
    rebalance_frequency: str = DEFAULT_REBALANCE_FREQUENCY
    data_source: str = DEFAULT_DATA_SOURCE
    calls_per_minute: int = 120
    max_gross_exposure: float = DEFAULT_MAX_GROSS_EXPOSURE
    warmup_days: Optional[int] = None
    cost_model: CostModel = field(default_factory=CostModel)
    validation: ValidationProtocol = field(default_factory=ValidationProtocol)
    notes: str = ""


def _clean_symbols(symbols: List[str]) -> List[str]:
    clean = []
    seen = set()
    for symbol in symbols:
        s = str(symbol or "").upper().strip()
        if not s or s in seen:
            continue
        seen.add(s)
        clean.append(s)
    if not clean:
        raise ValueError("At least one symbol is required.")
    return clean


def _is_rebalance_date(date: pd.Timestamp, previous: Optional[pd.Timestamp], frequency: str) -> bool:
    if previous is None:
        return True
    freq = frequency.lower().strip()
    if freq == "daily":
        return True
    if freq == "weekly":
        return date.isocalendar().week != previous.isocalendar().week or date.year != previous.year
    if freq == "monthly":
        return date.month != previous.month or date.year != previous.year
    if freq == "quarterly":
        return (date.month - 1) // 3 != (previous.month - 1) // 3 or date.year != previous.year
    raise ValueError("rebalance_frequency must be one of daily, weekly, monthly, quarterly")


def _merge_strategy_params(defaults: Dict[str, Any], overrides: Dict[str, Any]) -> Dict[str, Any]:
    """Merge user params over strategy defaults without erasing required event calendars.

    The frontend can legitimately submit {"events": []} when an older browser
    bundle or saved run was created before the event calendar was added.  For
    event strategies, an empty events list is never useful, so keep the default
    event calendar instead of replacing it with [].  Non-empty user event lists
    still override the defaults.
    """
    merged = {**(defaults or {})}
    for key, value in (overrides or {}).items():
        if key == "events" and isinstance(value, list) and len(value) == 0 and merged.get("events"):
            continue
        merged[key] = value
    return merged


def _cap_weights(weights: Dict[str, float], max_gross: float) -> Dict[str, float]:
    clean = {s: float(w) for s, w in weights.items() if math.isfinite(float(w)) and abs(float(w)) > 1e-12}
    gross = sum(abs(w) for w in clean.values())
    if gross <= 0:
        return {}
    if gross > max_gross:
        scale = max_gross / gross
        clean = {s: w * scale for s, w in clean.items()}
    return clean


class BacktestEngine:
    """Simulation core that enforces the signal-date/execution-date boundary."""

    def __init__(self, db: ResearchBacktestDB) -> None:
        self.db = db

    def run(self, request: BacktestRequest) -> Dict[str, Any]:
        run_id = uuid.uuid4().hex
        strategy = get_strategy(request.strategy_name)
        params = _merge_strategy_params(strategy.default_params(), request.strategy_params or {})

        # Event-study strategies can derive their universe from strategy_params.events,
        # so the Symbols textbox does not have to be perfectly synchronized with
        # the event calendar.
        derived_symbols: List[str] = []
        event_strategy_names = {
            "mega_release_event_window",
            "mistaken_ticker_day_before_after",
            "mega_release_accumulate_down",
        }
        if request.strategy_name in event_strategy_names:
            derived_symbols = extract_event_symbols(params)
        request.symbols = _clean_symbols([*(request.symbols or []), *derived_symbols])

        warmup_days = int(request.warmup_days or max(DEFAULT_WARMUP_DAYS, strategy.warmup_days(params)))
        symbols_with_benchmark = sorted(set(request.symbols + [request.benchmark_symbol.upper().strip()]))

        self.db.create_run(run_id, request.strategy_name, self._request_to_dict(request))
        try:
            portal = DataPortal(self.db, source=request.data_source, calls_per_minute=request.calls_per_minute)
            close, audit = portal.load_price_frame(
                symbols_with_benchmark,
                request.start_date,
                request.end_date,
                warmup_days=warmup_days,
            )
            if request.strategy_name == "mega_release_event_window":
                result = run_mega_release_event_study(
                    run_id=run_id,
                    request=request,
                    strategy=strategy,
                    params=params,
                    close=close,
                    audit=audit,
                )
            elif request.strategy_name == "mistaken_ticker_day_before_after":
                result = run_mistaken_ticker_day_before_after(
                    run_id=run_id,
                    request=request,
                    strategy=strategy,
                    params=params,
                    close=close,
                    audit=audit,
                )
            elif request.strategy_name == "mega_release_accumulate_down":
                result = run_mega_release_accumulate_down(
                    run_id=run_id,
                    request=request,
                    strategy=strategy,
                    params=params,
                    close=close,
                    audit=audit,
                )
            else:
                result = self._simulate(run_id, request, strategy, params, close, audit, warmup_days)
            self.db.finish_run(run_id, result)
            return result
        except Exception as exc:
            self.db.fail_run(run_id, f"{type(exc).__name__}: {str(exc)}")
            raise

    def _simulate(
        self,
        run_id: str,
        request: BacktestRequest,
        strategy: Any,
        params: Dict[str, Any],
        close: pd.DataFrame,
        audit: Any,
        warmup_days: int,
    ) -> Dict[str, Any]:
        benchmark = request.benchmark_symbol.upper().strip()
        trade_symbols = [s for s in request.symbols if s in close.columns]
        if not trade_symbols:
            raise RuntimeError("None of the requested trade symbols have usable price history.")
        sim_close = close.loc[(close.index >= pd.Timestamp(request.start_date)) & (close.index <= pd.Timestamp(request.end_date))]
        if len(sim_close) < 3:
            raise RuntimeError("Not enough trading days in the selected backtest range.")

        cash = float(request.initial_capital)
        shares: Dict[str, float] = {symbol: 0.0 for symbol in trade_symbols}
        cost_model = request.cost_model
        previous_rebalance_signal: Optional[pd.Timestamp] = None
        equity_curve: List[Dict[str, Any]] = []
        orders: List[Dict[str, Any]] = []
        weights_log: List[Dict[str, Any]] = []
        total_costs = 0.0
        total_turnover = 0.0
        rebalance_count = 0

        dates = list(sim_close.index)
        for i, date in enumerate(dates):
            prices_today = sim_close.loc[date, trade_symbols].dropna()
            if prices_today.empty:
                continue
            equity_before_trade = cash + sum(shares.get(sym, 0.0) * float(prices_today.get(sym, 0.0)) for sym in trade_symbols)

            # Signal is generated with data through the previous available close,
            # then executed at today's close.  This forbids same-bar execution.
            should_rebalance = False
            if i > 0:
                signal_date = dates[i - 1]
                if _is_rebalance_date(date, previous_rebalance_signal, request.rebalance_frequency):
                    should_rebalance = True
            else:
                signal_date = date

            if should_rebalance:
                view = DataView(close[trade_symbols], signal_date)
                raw_weights = strategy.generate_weights(view, params)
                target_weights = _cap_weights(raw_weights, max(0.0, float(request.max_gross_exposure)))
                investable_equity = max(0.0, equity_before_trade)
                symbols_to_trade = sorted(set(trade_symbols) | set(target_weights.keys()))
                rebalance_turnover = 0.0
                rebalance_orders = 0
                for symbol in symbols_to_trade:
                    price = prices_today.get(symbol)
                    if price is None or pd.isna(price) or float(price) <= 0:
                        continue
                    current_value = shares.get(symbol, 0.0) * float(price)
                    target_value = investable_equity * float(target_weights.get(symbol, 0.0))
                    delta_value = target_value - current_value
                    if abs(delta_value) < 1.0:
                        continue
                    notional = abs(delta_value)
                    trade_cost = notional * cost_model.proportional_cost + cost_model.commission_per_order
                    total_costs += trade_cost
                    total_turnover += notional / max(1.0, investable_equity)
                    rebalance_turnover += notional / max(1.0, investable_equity)
                    rebalance_orders += 1
                    delta_shares = delta_value / float(price)
                    shares[symbol] = shares.get(symbol, 0.0) + delta_shares
                    cash -= delta_value + trade_cost
                    orders.append(
                        {
                            "date": str(date.date()),
                            "signalDate": str(signal_date.date()),
                            "symbol": symbol,
                            "price": round(float(price), 6),
                            "deltaShares": round(float(delta_shares), 6),
                            "notional": round(float(delta_value), 2),
                            "cost": round(float(trade_cost), 4),
                            "targetWeight": round(float(target_weights.get(symbol, 0.0)), 6),
                            "boundary": "signal_close_t_minus_1_execute_close_t",
                        }
                    )
                previous_rebalance_signal = date
                rebalance_count += 1
                weights_log.append(
                    {
                        "date": str(date.date()),
                        "signalDate": str(signal_date.date()),
                        "weights": target_weights,
                        "turnover": round(rebalance_turnover, 6),
                        "orders": rebalance_orders,
                    }
                )

            equity = cash + sum(shares.get(sym, 0.0) * float(prices_today.get(sym, 0.0)) for sym in trade_symbols)
            gross_exposure = sum(abs(shares.get(sym, 0.0) * float(prices_today.get(sym, 0.0))) for sym in trade_symbols) / max(1.0, equity)
            equity_curve.append(
                {
                    "date": str(date.date()),
                    "equity": round(float(equity), 4),
                    "cash": round(float(cash), 4),
                    "grossExposure": round(float(gross_exposure), 6),
                }
            )

        stats = performance_stats(equity_curve)
        benchmark_curve = self._benchmark_curve(close, benchmark, request.start_date, request.end_date, request.initial_capital)
        benchmark_stats = performance_stats(benchmark_curve)
        train_curve = split_equity(equity_curve, request.validation.train_start, request.validation.train_end) if (request.validation.train_start or request.validation.train_end) else []
        test_curve = split_equity(equity_curve, request.validation.test_start, request.validation.test_end) if (request.validation.test_start or request.validation.test_end) else []

        warnings = list(audit.warnings)
        warnings.append("Prototype universe is user-supplied. To remove survivorship bias, add an as-of universe table before trusting broad-market conclusions.")
        warnings.append("Signals execute on the next bar. Strategies only see DataView prices on-or-before signalDate.")
        if request.validation.holdout_locked:
            warnings.append("Holdout protocol is recorded in the run result. Do not tune strategy parameters against the holdout repeatedly.")

        return {
            "runId": run_id,
            "createdAt": utc_now_iso(),
            "status": "done",
            "strategy": {
                "name": strategy.name,
                "description": strategy.description,
                "params": params,
            },
            "request": self._request_to_dict(request),
            "audit": {
                **asdict(audit),
                "pointInTimeBoundary": "strategy receives data <= signalDate; trades execute next bar",
                "executionPrice": "next available adjusted close in prototype",
                "knownPrototypeLimits": [
                    "Only price data is fully implemented in v0.",
                    "Fundamental PIT table exists but example strategies do not consume it yet.",
                    "User-supplied ticker lists are not survivorship-safe unless you supply an as-of universe.",
                ],
            },
            "metrics": {
                **stats,
                "benchmarkSymbol": benchmark,
                "benchmarkTotalReturnPct": benchmark_stats.get("totalReturnPct"),
                "excessTotalReturnPct": round((stats.get("totalReturnPct") or 0) - (benchmark_stats.get("totalReturnPct") or 0), 4),
                "totalCosts": round(float(total_costs), 4),
                "orders": len(orders),
                "rebalances": rebalance_count,
                "turnover": round(float(total_turnover), 6),
                "avgTurnoverPerRebalance": round(float(total_turnover) / rebalance_count, 6) if rebalance_count else None,
            },
            "validation": {
                "protocol": asdict(request.validation),
                "trainStats": performance_stats(train_curve) if train_curve else None,
                "holdoutStats": performance_stats(test_curve) if test_curve else None,
            },
            "equityCurve": equity_curve,
            "benchmarkCurve": benchmark_curve,
            "monthlyReturns": monthly_returns(equity_curve),
            "orders": orders[-500:],
            "weightsLog": weights_log[-200:],
            "warnings": warnings,
        }

    @staticmethod
    def _benchmark_curve(close: pd.DataFrame, symbol: str, start: str, end: str, initial_capital: float) -> List[Dict[str, Any]]:
        if symbol not in close.columns:
            return []
        series = close.loc[(close.index >= pd.Timestamp(start)) & (close.index <= pd.Timestamp(end)), symbol].dropna()
        if series.empty:
            return []
        base = float(series.iloc[0])
        return [
            {"date": str(idx.date()), "equity": round(float(initial_capital) * float(price) / base, 4)}
            for idx, price in series.items()
            if base > 0
        ]

    @staticmethod
    def _request_to_dict(request: BacktestRequest) -> Dict[str, Any]:
        return {
            **asdict(request),
            "cost_model": asdict(request.cost_model),
            "validation": asdict(request.validation),
        }
