from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import pandas as pd

from .config import DEFAULT_DATA_SOURCE
from .providers import FMPProvider
from .storage import ResearchBacktestDB


def _date_minus_days(date_str: str, days: int) -> str:
    return (dt.date.fromisoformat(date_str) - dt.timedelta(days=days)).isoformat()


@dataclass
class DataAudit:
    symbols_requested: List[str]
    symbols_loaded: List[str]
    missing_symbols: List[str]
    start_date: str
    end_date: str
    warmup_start_date: str
    source: str
    warnings: List[str]
    api_calls: int = 0
    cache_hits: int = 0


class DataPortal:
    """Point-in-time data access for strategies.

    Strategies should never call providers directly.  They receive a DataView
    that only exposes data dated on-or-before the signal date.
    """

    def __init__(
        self,
        db: ResearchBacktestDB,
        source: str = DEFAULT_DATA_SOURCE,
        calls_per_minute: int = 120,
    ) -> None:
        self.db = db
        self.source = source
        if source != "fmp":
            raise ValueError("Prototype currently supports source='fmp'. Add providers without changing strategies.")
        self.provider = FMPProvider(db, calls_per_minute=calls_per_minute)

    def ensure_prices(self, symbols: List[str], start: str, end: str) -> None:
        for symbol in symbols:
            coverage = self.db.price_coverage(symbol, start, end, self.source)
            # Crude but safe: fetch whenever coverage is too sparse for the requested window.
            if int(coverage.get("n") or 0) < 20:
                self.provider.fetch_daily_prices(symbol, start, end)

    def load_price_frame(
        self,
        symbols: List[str],
        start: str,
        end: str,
        warmup_days: int,
    ) -> tuple[pd.DataFrame, DataAudit]:
        clean_symbols = sorted({s.upper().strip() for s in symbols if s and s.strip()})
        warmup_start = _date_minus_days(start, max(0, int(warmup_days)))
        self.ensure_prices(clean_symbols, warmup_start, end)
        rows = self.db.load_prices(clean_symbols, warmup_start, end, self.source)
        if not rows:
            raise RuntimeError("No price rows were loaded. Check ticker symbols, dates, and FMP API access.")
        frame = pd.DataFrame(rows)
        frame["date"] = pd.to_datetime(frame["date"])
        close = frame.pivot_table(index="date", columns="symbol", values="adj_close", aggfunc="last").sort_index()
        close = close.dropna(how="all")
        loaded = [c for c in close.columns if close[c].notna().sum() >= 20]
        missing = [s for s in clean_symbols if s not in loaded]
        warnings: List[str] = []
        if missing:
            warnings.append(f"Missing or sparse price history: {', '.join(missing[:20])}")
        if len(loaded) < len(clean_symbols):
            close = close[loaded]
        audit = DataAudit(
            symbols_requested=clean_symbols,
            symbols_loaded=loaded,
            missing_symbols=missing,
            start_date=start,
            end_date=end,
            warmup_start_date=warmup_start,
            source=self.source,
            warnings=warnings,
            api_calls=self.provider.api_calls,
            cache_hits=self.provider.cache_hits,
        )
        return close, audit


class DataView:
    """Read-only data window handed to a strategy at a signal date."""

    def __init__(self, prices: pd.DataFrame, as_of: pd.Timestamp) -> None:
        self.as_of = as_of
        self.prices = prices.loc[prices.index <= as_of].copy()

    @property
    def symbols(self) -> List[str]:
        return list(self.prices.columns)

    def history(self, bars: Optional[int] = None) -> pd.DataFrame:
        if bars is None:
            return self.prices.copy()
        return self.prices.tail(max(1, int(bars))).copy()

    def latest_prices(self) -> Dict[str, float]:
        row = self.prices.ffill().iloc[-1]
        return {str(k): float(v) for k, v in row.dropna().items()}
