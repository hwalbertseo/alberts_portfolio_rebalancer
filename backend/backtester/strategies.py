from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Protocol

import numpy as np
import pandas as pd

from .data import DataView




DEFAULT_MISTAKEN_TICKER_EVENTS = [
    {
        "symbol": "SIGL",
        "eventName": "Signal app / Signal Advance ticker confusion",
        "eventType": "ticker_confusion",
        "eventDate": "2021-01-07",
        "knownDate": "2021-01-07",
        "materialityScore": 90,
    },
    {
        "symbol": "ZOOM",
        "eventName": "Zoom Video IPO / Zoom Technologies ticker confusion",
        "eventType": "ticker_confusion",
        "eventDate": "2019-04-18",
        "knownDate": "2019-03-22",
        "materialityScore": 85,
    },
    {
        "symbol": "TWTRQ",
        "eventName": "Twitter IPO / Tweeter Home Entertainment ticker confusion",
        "eventType": "ticker_confusion",
        "eventDate": "2013-10-04",
        "knownDate": "2013-09-12",
        "materialityScore": 80,
    },
    {
        "symbol": "CMGR",
        "eventName": "Clubhouse app / Clubhouse Media ticker confusion",
        "eventType": "ticker_confusion",
        "eventDate": "2021-02-01",
        "knownDate": "2021-01-24",
        "materialityScore": 70,
    },
]

class Strategy(Protocol):
    name: str
    description: str

    def default_params(self) -> Dict[str, Any]: ...
    def warmup_days(self, params: Dict[str, Any]) -> int: ...
    def generate_weights(self, data: DataView, params: Dict[str, Any]) -> Dict[str, float]: ...


def _normalize_long_only(weights: Dict[str, float], max_gross: float = 1.0) -> Dict[str, float]:
    clean = {k: max(0.0, float(v)) for k, v in weights.items() if v is not None and float(v) > 0}
    gross = sum(clean.values())
    if gross <= 0:
        return {}
    scale = min(float(max_gross), 1.0) / gross
    return {k: round(v * scale, 8) for k, v in clean.items()}


@dataclass
class EqualWeightStrategy:
    name: str = "equal_weight"
    description: str = "Equal-weight all symbols with available prices. Useful as a sanity baseline."

    def default_params(self) -> Dict[str, Any]:
        return {"max_positions": 50}

    def warmup_days(self, params: Dict[str, Any]) -> int:
        return 5

    def generate_weights(self, data: DataView, params: Dict[str, Any]) -> Dict[str, float]:
        max_positions = int(params.get("max_positions", 50))
        latest = data.latest_prices()
        symbols = sorted(latest.keys())[:max_positions]
        if not symbols:
            return {}
        return {symbol: 1.0 / len(symbols) for symbol in symbols}


@dataclass
class MomentumTopNStrategy:
    name: str = "momentum_top_n"
    description: str = "Rank by trailing momentum using only prices visible at the signal date, then equal-weight top N."

    def default_params(self) -> Dict[str, Any]:
        return {"lookback_days": 126, "skip_recent_days": 5, "top_n": 5, "min_price": 1.0}

    def warmup_days(self, params: Dict[str, Any]) -> int:
        return int(params.get("lookback_days", 126)) + int(params.get("skip_recent_days", 5)) + 20

    def generate_weights(self, data: DataView, params: Dict[str, Any]) -> Dict[str, float]:
        lookback = int(params.get("lookback_days", 126))
        skip = int(params.get("skip_recent_days", 5))
        top_n = int(params.get("top_n", 5))
        min_price = float(params.get("min_price", 1.0))
        prices = data.history(lookback + skip + 5).ffill()
        if len(prices) < lookback + skip + 1:
            return {}
        end = prices.iloc[-1 - skip]
        start = prices.iloc[-1 - skip - lookback]
        momentum = (end / start - 1.0).replace([float("inf"), float("-inf")], pd.NA).dropna()
        latest = prices.iloc[-1]
        momentum = momentum[latest[momentum.index] >= min_price]
        selected = list(momentum.sort_values(ascending=False).head(top_n).index)
        if not selected:
            return {}
        return {symbol: 1.0 / len(selected) for symbol in selected}


@dataclass
class SMATrendFilterStrategy:
    name: str = "sma_trend_filter"
    description: str = "Own symbols only when they are above their moving average. Cash otherwise."

    def default_params(self) -> Dict[str, Any]:
        return {"sma_days": 200, "max_positions": 50}

    def warmup_days(self, params: Dict[str, Any]) -> int:
        return int(params.get("sma_days", 200)) + 20

    def generate_weights(self, data: DataView, params: Dict[str, Any]) -> Dict[str, float]:
        sma_days = int(params.get("sma_days", 200))
        max_positions = int(params.get("max_positions", 50))
        prices = data.history(sma_days + 5).ffill()
        if len(prices) < sma_days:
            return {}
        latest = prices.iloc[-1]
        sma = prices.tail(sma_days).mean()
        selected = sorted([s for s in prices.columns if latest.get(s, 0) > sma.get(s, float("inf"))])[:max_positions]
        if not selected:
            return {}
        return {symbol: 1.0 / len(selected) for symbol in selected}


@dataclass
class MegaReleaseEventWindowStrategy:
    name: str = "mega_release_event_window"
    description: str = (
        "Event-study module for mega game/movie/content releases. It tests where "
        "price tends to spike around trailers, preorder dates, review embargoes, and release dates."
    )

    def default_params(self) -> Dict[str, Any]:
        return {
            "events": [
                {
                    "symbol": "TTWO",
                    "eventName": "Grand Theft Auto V release",
                    "eventType": "release",
                    "eventDate": "2013-09-17",
                    "knownDate": "2013-01-31",
                    "materialityScore": 95,
                },
                {
                    "symbol": "TTWO",
                    "eventName": "Red Dead Redemption 2 trailer 1",
                    "eventType": "trailer_initial",
                    "eventDate": "2016-10-20",
                    "knownDate": "2016-10-18",
                    "materialityScore": 80,
                },
                {
                    "symbol": "TTWO",
                    "eventName": "Red Dead Redemption 2 release",
                    "eventType": "release",
                    "eventDate": "2018-10-26",
                    "knownDate": "2018-02-01",
                    "materialityScore": 90,
                },
                {
                    "symbol": "TTWO",
                    "eventName": "Grand Theft Auto VI trailer 1",
                    "eventType": "trailer_initial",
                    "eventDate": "2023-12-05",
                    "knownDate": "2023-11-08",
                    "materialityScore": 95,
                },
                {
                    "symbol": "EA",
                    "eventName": "Battlefield 2042 reveal trailer",
                    "eventType": "trailer_initial",
                    "eventDate": "2021-06-09",
                    "knownDate": "2021-06-01",
                    "materialityScore": 65,
                },
                {
                    "symbol": "EA",
                    "eventName": "Battlefield 2042 release",
                    "eventType": "release",
                    "eventDate": "2021-11-19",
                    "knownDate": "2021-06-09",
                    "materialityScore": 65,
                },
                {
                    "symbol": "EA",
                    "eventName": "Star Wars Jedi: Survivor release",
                    "eventType": "release",
                    "eventDate": "2023-04-28",
                    "knownDate": "2022-12-08",
                    "materialityScore": 55,
                },
                {
                    "symbol": "EA",
                    "eventName": "EA Sports FC 24 release",
                    "eventType": "release",
                    "eventDate": "2023-09-29",
                    "knownDate": "2023-07-13",
                    "materialityScore": 70,
                },
            ],
            "pre_event_windows": [1, 2, 3, 5, 10, 20, 30, 45, 60, 90],
            "post_event_windows": [1, 2, 3, 5, 10, 20, 30],
            "entry_offsets": [-120, -90, -60, -45, -30, -20, -14, -10, -7, -5, -3, -2, -1],
            "exit_offsets": [-30, -20, -14, -10, -7, -5, -3, -2, -1, 0, 1, 2, 3, 5, 10, 20, 30],
            "spike_horizons": [1, 3, 5, 10],
            "scan_days_before": 120,
            "min_events_per_window": 2,
            "event_date_mode": "on_or_after",
            "require_known_date_before_entry": True,
            "known_date_execution_lag_days": 1,
        }

    def warmup_days(self, params: Dict[str, Any]) -> int:
        scan_days = int(params.get("scan_days_before", 120) or 120)
        entry_offsets = params.get("entry_offsets") or [-120]
        try:
            deepest_entry = abs(min(int(x) for x in entry_offsets))
        except Exception:
            deepest_entry = 120
        return max(260, scan_days + deepest_entry + 30)

    def generate_weights(self, data: DataView, params: Dict[str, Any]) -> Dict[str, float]:
        # The engine handles this strategy as an event study before the normal
        # rebalance simulator, so generate_weights is intentionally unused.
        return {}


@dataclass
class MistakenTickerDayBeforeAfterStrategy:
    name: str = "mistaken_ticker_day_before_after"
    description: str = (
        "Event strategy for ticker-name confusion trades: buy the confused ticker "
        "one trading day before the catalyst and exit one trading day after."
    )

    def default_params(self) -> Dict[str, Any]:
        return {
            "events": DEFAULT_MISTAKEN_TICKER_EVENTS,
            "entry_offset": -1,
            "exit_offset": 1,
            "allocation_pct": 1.0,
            # Most historical ticker-confusion spikes were not knowable one day before.
            # Keep this off by default so the strategy can measure the T-1 -> T+1 pattern,
            # then turn it on when testing a live-tradable pre-announced confusion setup.
            "require_known_date_before_entry": False,
            "event_date_mode": "on_or_after",
            "min_materiality_score": 0,
            "min_order_value": 25,
        }

    def warmup_days(self, params: Dict[str, Any]) -> int:
        return 30

    def generate_weights(self, data: DataView, params: Dict[str, Any]) -> Dict[str, float]:
        # The engine handles this as a tradable event strategy, not a rebalance strategy.
        return {}


@dataclass
class MegaReleaseAccumulateDownStrategy:
    name: str = "mega_release_accumulate_down"
    description: str = (
        "Tradable mega-release hype-harvest strategy: enter months before a known release, "
        "add only on controlled drawdowns, and exit before release/review risk."
    )

    def default_params(self) -> Dict[str, Any]:
        base = MegaReleaseEventWindowStrategy().default_params()
        return {
            "events": base["events"],
            # Start the release-cycle position early enough to catch hype build-up.
            "initial_entry_offset": -120,
            # Default is now a pre-release exit, not T+1.  The old T+1 exit was
            # measuring launch/review risk, not the pre-event hype spike.
            "exit_offset": -45,
            "stop_new_buys_offset": -60,
            # Optional train-selected timing.  Leave false unless a train/holdout
            # split is set, otherwise the selected exit is in-sample.
            "auto_select_exit_offset": False,
            "candidate_exit_offsets": [-70, -60, -55, -50, -45, -40, -35, -30, -25, -20],
            "selection_metric": "avgExcessReturnPct",
            "min_events_per_window": 2,
            "buy_amount": 10000,
            "buy_pct_of_equity": 0.10,
            "max_event_cap": 30000,
            "max_event_cap_pct_of_equity": 0.30,
            "dip_trigger_pct": 5.0,
            "min_days_between_buys": 5,
            "max_buys_per_event": 3,
            # Drawdown adds are allowed only while the trade is still behaving
            # like a normal pullback, not a broken release thesis.
            "max_drawdown_from_first_buy_pct": 20.0,
            "max_underperformance_vs_benchmark_pct": 12.0,
            # Realistic risk controls: sell next close after the signal close.
            "take_profit_pct": 15.0,
            "stop_loss_pct": 25.0,
            "require_known_date_before_entry": True,
            "known_date_execution_lag_days": 1,
            "event_date_mode": "on_or_after",
            "min_materiality_score": 0,
            "min_order_value": 25,
        }

    def warmup_days(self, params: Dict[str, Any]) -> int:
        initial_entry = abs(int(params.get("initial_entry_offset", -100) or -100))
        return max(260, initial_entry + 90)

    def generate_weights(self, data: DataView, params: Dict[str, Any]) -> Dict[str, float]:
        # The engine handles this as a tradable event strategy, not a rebalance strategy.
        return {}


DEFAULT_INLINE_CODE = '''\
def generate_weights(data, params):
    """Return {symbol: target_weight} using only data available at signal date.

    Available helpers:
    - data.history(n): DataFrame of adjusted closes through signal date
    - data.latest_prices(): dict of latest visible prices
    - pd, np, math
    """
    lookback = int(params.get("lookback_days", 126))
    top_n = int(params.get("top_n", 3))
    min_price = float(params.get("min_price", 1.0))

    prices = data.history(lookback + 1).ffill()
    if len(prices) < lookback + 1:
        return {}

    latest = prices.iloc[-1]
    start = prices.iloc[-1 - lookback]
    momentum = (latest / start - 1.0).replace([float("inf"), float("-inf")], pd.NA).dropna()
    momentum = momentum[latest[momentum.index] >= min_price]
    selected = list(momentum.sort_values(ascending=False).head(top_n).index)
    if not selected:
        return {}
    return {symbol: 1.0 / len(selected) for symbol in selected}
'''


@dataclass
class InlinePythonStrategy:
    name: str = "custom_inline"
    description: str = "Write a Python generate_weights(data, params) function directly in the UI. Local research only."

    def default_params(self) -> Dict[str, Any]:
        return {
            "code": DEFAULT_INLINE_CODE,
            "params": {"lookback_days": 126, "top_n": 3, "min_price": 1.0},
            "warmup_days": 260,
        }

    def warmup_days(self, params: Dict[str, Any]) -> int:
        try:
            return int(params.get("warmup_days", 260))
        except Exception:
            return 260

    def generate_weights(self, data: DataView, params: Dict[str, Any]) -> Dict[str, float]:
        code = str(params.get("code") or DEFAULT_INLINE_CODE)
        user_params = params.get("params") if isinstance(params.get("params"), dict) else params
        namespace: Dict[str, Any] = {
            "pd": pd,
            "np": np,
            "math": math,
            "float": float,
            "int": int,
            "len": len,
            "sum": sum,
            "min": min,
            "max": max,
            "abs": abs,
            "round": round,
            "sorted": sorted,
            "range": range,
            "enumerate": enumerate,
            "zip": zip,
            "list": list,
            "dict": dict,
            "set": set,
            "print": print,
        }
        globals_dict = {"__builtins__": namespace, "pd": pd, "np": np, "math": math}
        locals_dict: Dict[str, Any] = {}
        exec(compile(code, "<custom_inline_strategy>", "exec"), globals_dict, locals_dict)
        fn = locals_dict.get("generate_weights") or globals_dict.get("generate_weights")
        if not callable(fn):
            raise ValueError("Inline strategy must define generate_weights(data, params).")
        result = fn(data, user_params)
        if not isinstance(result, dict):
            raise ValueError("generate_weights must return a dict like {'SPY': 0.5, 'QQQ': 0.5}.")
        cleaned: Dict[str, float] = {}
        for symbol, weight in result.items():
            s = str(symbol).upper().strip()
            if not s:
                continue
            w = float(weight)
            if math.isfinite(w) and abs(w) > 1e-12:
                cleaned[s] = w
        return cleaned


STRATEGIES: Dict[str, Strategy] = {
    "equal_weight": EqualWeightStrategy(),
    "momentum_top_n": MomentumTopNStrategy(),
    "sma_trend_filter": SMATrendFilterStrategy(),
    "mega_release_event_window": MegaReleaseEventWindowStrategy(),
    "mistaken_ticker_day_before_after": MistakenTickerDayBeforeAfterStrategy(),
    "mega_release_accumulate_down": MegaReleaseAccumulateDownStrategy(),
    "custom_inline": InlinePythonStrategy(),
}


def list_strategies() -> List[Dict[str, Any]]:
    return [
        {
            "name": strategy.name,
            "description": strategy.description,
            "defaultParams": strategy.default_params(),
        }
        for strategy in STRATEGIES.values()
    ]


def get_strategy(name: str) -> Strategy:
    key = str(name or "").strip()
    if key not in STRATEGIES:
        raise KeyError(f"Unknown strategy '{name}'. Available: {', '.join(STRATEGIES)}")
    return STRATEGIES[key]
