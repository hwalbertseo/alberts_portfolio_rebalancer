from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

TRADING_DAYS_PER_YEAR = 252


def _safe_float(value: Any) -> Optional[float]:
    try:
        out = float(value)
        if not math.isfinite(out):
            return None
        return out
    except Exception:
        return None


def max_drawdown(equity: pd.Series) -> Dict[str, Any]:
    if equity.empty:
        return {"maxDrawdownPct": None}
    running_max = equity.cummax()
    drawdown = equity / running_max - 1.0
    trough_date = drawdown.idxmin()
    max_dd = float(drawdown.min())
    peak_date = equity.loc[:trough_date].idxmax()
    return {
        "maxDrawdownPct": round(max_dd * 100, 4),
        "maxDrawdownPeakDate": str(pd.Timestamp(peak_date).date()),
        "maxDrawdownTroughDate": str(pd.Timestamp(trough_date).date()),
    }


def performance_stats(equity_curve: List[Dict[str, Any]], risk_free_rate: float = 0.0) -> Dict[str, Any]:
    if not equity_curve:
        return {}
    df = pd.DataFrame(equity_curve)
    df["date"] = pd.to_datetime(df["date"])
    equity = df.set_index("date")["equity"].astype(float).sort_index()
    returns = equity.pct_change(fill_method=None).dropna()
    total_return = equity.iloc[-1] / equity.iloc[0] - 1.0
    days = max(1, (equity.index[-1] - equity.index[0]).days)
    years = days / 365.25
    cagr = (equity.iloc[-1] / equity.iloc[0]) ** (1.0 / years) - 1.0 if years > 0 else np.nan
    vol = returns.std(ddof=0) * math.sqrt(TRADING_DAYS_PER_YEAR) if len(returns) else np.nan
    excess_daily = returns - risk_free_rate / TRADING_DAYS_PER_YEAR
    sharpe = excess_daily.mean() / returns.std(ddof=0) * math.sqrt(TRADING_DAYS_PER_YEAR) if len(returns) > 1 and returns.std(ddof=0) > 0 else None
    downside = returns[returns < 0]
    sortino = excess_daily.mean() / downside.std(ddof=0) * math.sqrt(TRADING_DAYS_PER_YEAR) if len(downside) > 1 and downside.std(ddof=0) > 0 else None
    wins = returns[returns > 0]
    dd = max_drawdown(equity)
    max_dd_abs = abs((dd.get("maxDrawdownPct") or 0) / 100.0)
    return {
        "startDate": str(equity.index[0].date()),
        "endDate": str(equity.index[-1].date()),
        "tradingDays": int(len(equity)),
        "startEquity": round(float(equity.iloc[0]), 2),
        "endEquity": round(float(equity.iloc[-1]), 2),
        "totalReturnPct": round(float(total_return) * 100, 4),
        "cagrPct": round(float(cagr) * 100, 4) if math.isfinite(float(cagr)) else None,
        "annualVolPct": round(float(vol) * 100, 4) if math.isfinite(float(vol)) else None,
        "sharpe": round(float(sharpe), 4) if sharpe is not None else None,
        "sortino": round(float(sortino), 4) if sortino is not None else None,
        "dailyHitRatePct": round(100.0 * len(wins) / len(returns), 4) if len(returns) else None,
        "bestDayPct": round(float(returns.max()) * 100, 4) if len(returns) else None,
        "worstDayPct": round(float(returns.min()) * 100, 4) if len(returns) else None,
        "calmar": round(float(cagr) / max_dd_abs, 4) if max_dd_abs > 0 and math.isfinite(float(cagr)) else None,
        **dd,
    }


def monthly_returns(equity_curve: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not equity_curve:
        return []
    df = pd.DataFrame(equity_curve)
    df["date"] = pd.to_datetime(df["date"])
    equity = df.set_index("date")["equity"].astype(float).sort_index()
    monthly = equity.resample("ME").last().pct_change(fill_method=None).dropna()
    return [
        {"month": str(idx.date())[:7], "returnPct": round(float(value) * 100, 4)}
        for idx, value in monthly.items()
    ]


def split_equity(equity_curve: List[Dict[str, Any]], start: Optional[str], end: Optional[str]) -> List[Dict[str, Any]]:
    if not start and not end:
        return equity_curve
    out = []
    for row in equity_curve:
        d = str(row.get("date"))[:10]
        if start and d < start:
            continue
        if end and d > end:
            continue
        out.append(row)
    return out
