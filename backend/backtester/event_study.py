from __future__ import annotations

import datetime as dt
import math
from statistics import median
from typing import Any, Dict, Iterable, List, Optional, Tuple

import pandas as pd

from .metrics import monthly_returns, performance_stats, split_equity
from .storage import utc_now_iso


def _safe_float(value: Any) -> Optional[float]:
    try:
        out = float(value)
        if math.isfinite(out):
            return out
        return None
    except Exception:
        return None


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return int(default)


def _parse_date(value: Any) -> Optional[dt.date]:
    if value is None:
        return None
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except Exception:
        return None


def _clean_symbol(value: Any) -> str:
    return str(value or "").upper().strip()


def extract_event_symbols(params: Dict[str, Any]) -> List[str]:
    symbols: List[str] = []
    for event in params.get("events") or []:
        if not isinstance(event, dict):
            continue
        symbol = _clean_symbol(event.get("symbol"))
        if symbol and symbol not in symbols:
            symbols.append(symbol)
    return symbols


def _as_int_list(value: Any, default: Iterable[int], *, min_value: int = 1, max_value: int = 756) -> List[int]:
    raw = value if isinstance(value, list) else list(default)
    out: List[int] = []
    for item in raw:
        n = _safe_int(item, 0)
        if min_value <= n <= max_value and n not in out:
            out.append(n)
    return sorted(out) if out else sorted(list(default))


def _as_offset_list(value: Any, default: Iterable[int], *, min_value: int = -756, max_value: int = 756) -> List[int]:
    raw = value if isinstance(value, list) else list(default)
    out: List[int] = []
    for item in raw:
        n = _safe_int(item, 0)
        if min_value <= n <= max_value and n not in out:
            out.append(n)
    return sorted(out) if out else sorted(list(default))


def _nearest_trading_pos(index: pd.DatetimeIndex, event_date: dt.date, mode: str = "on_or_after") -> Optional[int]:
    if index.empty:
        return None
    ts = pd.Timestamp(event_date)
    pos = int(index.searchsorted(ts, side="left"))
    if pos < len(index) and index[pos].date() == event_date:
        return pos
    if mode == "on_or_before":
        pos -= 1
    if 0 <= pos < len(index):
        return pos
    return None


def _pct(series: pd.Series, start_pos: int, end_pos: int) -> Optional[float]:
    if start_pos < 0 or end_pos < 0 or start_pos >= len(series) or end_pos >= len(series) or end_pos <= start_pos:
        return None
    start = _safe_float(series.iloc[start_pos])
    end = _safe_float(series.iloc[end_pos])
    if start is None or end is None or start <= 0:
        return None
    return (end / start - 1.0) * 100.0


def _round(value: Any, digits: int = 4) -> Optional[float]:
    x = _safe_float(value)
    return round(x, digits) if x is not None else None


def _offset_label(offset: int) -> str:
    if offset == 0:
        return "T"
    if offset < 0:
        return f"T{offset}"
    return f"T+{offset}"


def _window_label(entry_offset: int, exit_offset: int) -> str:
    return f"{_offset_label(entry_offset)} → {_offset_label(exit_offset)}"


def _event_label(event: Dict[str, Any]) -> str:
    return str(event.get("eventName") or event.get("name") or event.get("title") or event.get("event_type") or event.get("eventType") or "Mega-release event")


def _event_type(event: Dict[str, Any]) -> str:
    return str(event.get("eventType") or event.get("event_type") or "release").strip() or "release"


def _bucket_label(start_offset: int, end_offset: int) -> str:
    if start_offset == end_offset:
        return _offset_label(start_offset)
    return _window_label(start_offset, end_offset)


def _summarize(records: List[Dict[str, Any]], group_fields: List[str], min_count: int = 1) -> List[Dict[str, Any]]:
    groups: Dict[Tuple[Any, ...], List[Dict[str, Any]]] = {}
    for record in records:
        value = _safe_float(record.get("returnPct"))
        if value is None:
            continue
        key = tuple(record.get(field) for field in group_fields)
        groups.setdefault(key, []).append(record)

    out: List[Dict[str, Any]] = []
    for key, rows in groups.items():
        if len(rows) < min_count:
            continue
        returns = [float(row["returnPct"]) for row in rows if _safe_float(row.get("returnPct")) is not None]
        excess = [float(row["excessReturnPct"]) for row in rows if _safe_float(row.get("excessReturnPct")) is not None]
        if not returns:
            continue
        item = {field: key[idx] for idx, field in enumerate(group_fields)}
        avg_return = round(sum(returns) / len(returns), 4)
        item.update(
            {
                "count": len(returns),
                "avgReturnPct": avg_return,
                "medianReturnPct": round(float(median(returns)), 4),
                "winRatePct": round(100.0 * sum(1 for x in returns if x > 0) / len(returns), 4),
                "bestReturnPct": round(max(returns), 4),
                "worstReturnPct": round(min(returns), 4),
                "avgExcessReturnPct": round(sum(excess) / len(excess), 4) if excess else None,
            }
        )
        if "entryOffset" in item and "exitOffset" in item:
            try:
                span = max(1, int(item["exitOffset"]) - int(item["entryOffset"]))
                item["tradingDaysHeld"] = span
                item["avgReturnPerDayPct"] = round(avg_return / span, 4)
            except Exception:
                pass
        out.append(item)

    out.sort(key=lambda x: (x.get("avgReturnPct") if x.get("avgReturnPct") is not None else -999999), reverse=True)
    return out


def _build_benchmark_series(close: pd.DataFrame, benchmark_symbol: str, index: pd.DatetimeIndex) -> Optional[pd.Series]:
    benchmark = _clean_symbol(benchmark_symbol)
    if not benchmark or benchmark not in close.columns:
        return None
    series = close[benchmark].dropna().reindex(index).ffill()
    if series.dropna().empty:
        return None
    return series


def run_mega_release_event_study(
    *,
    run_id: str,
    request: Any,
    strategy: Any,
    params: Dict[str, Any],
    close: pd.DataFrame,
    audit: Any,
) -> Dict[str, Any]:
    """Analyze event-aligned price behavior around trailers, preorders and releases.

    This is the exploratory research mode.  It finds candidate event-relative
    windows, but it now respects the same point-in-time boundary used by the
    tradable strategies: when require_known_date_before_entry=true, a tested
    window is eligible only if the event was known by the window entry date.
    If a train window is supplied, the displayed "best" window is selected from
    train events only; holdout stats then evaluate that fixed choice.
    """

    event_infos, skipped_events = _event_rows_from_params(params, close, request)
    if not event_infos:
        reasons = "; ".join(str(x.get("reason")) for x in skipped_events[:8])
        raise RuntimeError(f"No mega-release events could be analyzed. {reasons}")

    diagnostics = _collect_event_diagnostics(event_infos, params, request)
    event_rows = diagnostics.get("events", [])
    trade_records = diagnostics.get("tradeRecords", [])

    min_events_per_window = max(1, _safe_int(params.get("min_events_per_window"), 1))
    selection_records = trade_records
    selected_on_train = False
    if _validation_has_window(request.validation.train_start, request.validation.train_end):
        selected_on_train = True
        selection_records = _filter_records_by_event_date(
            trade_records,
            request.validation.train_start,
            request.validation.train_end,
        )

    selection_window_stats = _summarize(
        selection_records,
        ["windowType", "windowLabel", "entryOffset", "exitOffset"],
        min_events_per_window,
    )
    best_window = selection_window_stats[0] if selection_window_stats else None

    equity_curve: List[Dict[str, Any]] = []
    orders: List[Dict[str, Any]] = []
    if best_window:
        label = best_window.get("windowLabel")
        window_type = best_window.get("windowType")
        equity = float(request.initial_capital)
        equity_curve.append({"date": str(request.start_date), "equity": round(equity, 4), "cash": round(equity, 4), "grossExposure": 0.0})
        selected_trades = sorted(
            [r for r in trade_records if r.get("windowLabel") == label and r.get("windowType") == window_type],
            key=lambda r: str(r.get("exitDate") or ""),
        )
        for trade in selected_trades:
            ret = float(trade["returnPct"]) / 100.0
            entry_equity = equity
            entry_price = _safe_float(trade.get("entryPrice")) or 0.0
            exit_price = _safe_float(trade.get("exitPrice")) or 0.0
            shares = entry_equity / entry_price if entry_price > 0 else 0.0
            equity *= 1.0 + ret
            equity_curve.append({"date": trade["exitDate"], "equity": round(equity, 4), "cash": round(equity, 4), "grossExposure": 0.0})
            orders.append(
                {
                    "date": trade["entryDate"],
                    "signalDate": trade.get("knownEligibleDate") or trade["entryDate"],
                    "symbol": trade["symbol"],
                    "price": round(float(entry_price), 6),
                    "deltaShares": round(float(shares), 6),
                    "notional": round(entry_equity, 2),
                    "cost": 0,
                    "targetWeight": 1.0,
                    "boundary": f"event_study_{label}",
                    "eventName": trade["eventName"],
                }
            )
            orders.append(
                {
                    "date": trade["exitDate"],
                    "signalDate": trade["entryDate"],
                    "symbol": trade["symbol"],
                    "price": round(float(exit_price), 6),
                    "deltaShares": round(float(-shares), 6),
                    "notional": round(-(shares * exit_price), 2),
                    "cost": 0,
                    "targetWeight": 0.0,
                    "boundary": f"event_study_{label}",
                    "eventName": trade["eventName"],
                }
            )

    best_hypothesis = "No eligible timing window had enough events. Add more historical rows or lower min_events_per_window."
    if best_window:
        source = "train window" if selected_on_train else "eligible full sample"
        best_hypothesis = (
            f"Best tested window by average raw return was {best_window.get('windowLabel')} "
            f"({best_window.get('windowType')}) with avg {best_window.get('avgReturnPct')}% "
            f"across {best_window.get('count')} {source} event(s). Treat this as a hypothesis, not proof."
        )

    benchmark_curve = _benchmark_curve_for_request(close, request)
    benchmark_stats = performance_stats(benchmark_curve)
    stats = performance_stats(equity_curve)
    train_curve = split_equity(equity_curve, request.validation.train_start, request.validation.train_end) if _validation_has_window(request.validation.train_start, request.validation.train_end) else []
    holdout_curve = split_equity(equity_curve, request.validation.test_start, request.validation.test_end) if _validation_has_window(request.validation.test_start, request.validation.test_end) else []

    benchmark_symbol = _clean_symbol(request.benchmark_symbol)
    metrics = {
        **stats,
        "benchmarkSymbol": benchmark_symbol,
        "benchmarkTotalReturnPct": benchmark_stats.get("totalReturnPct"),
        "excessTotalReturnPct": round((stats.get("totalReturnPct") or 0) - (benchmark_stats.get("totalReturnPct") or 0), 4),
        "eventsAnalyzed": len(event_rows),
        "windowsTested": len(diagnostics.get("bestWindowStats", [])),
        "bestAvgReturnPct": best_window.get("avgReturnPct") if best_window else None,
        "bestMedianReturnPct": best_window.get("medianReturnPct") if best_window else None,
        "bestWinRatePct": best_window.get("winRatePct") if best_window else None,
        "bestWindow": best_window.get("windowLabel") if best_window else None,
        "bestWindowType": best_window.get("windowType") if best_window else None,
        "avgBestSpikeDaysBefore": (diagnostics.get("spikeSummary") or [{}])[0].get("avgDaysBeforeStart") if diagnostics.get("spikeSummary") else None,
        "selectedOnTrain": selected_on_train,
    }

    warnings = list(getattr(audit, "warnings", []) or [])
    warnings.extend(
        [
            "Mega-release module is an event study. It tests event-relative windows and spike timing; it does not prove tradability by itself.",
            "When require_known_date_before_entry=true, windows whose entry date predates knownDate are excluded to avoid lookahead.",
            "For release-cycle trades, materiality matters: one game can move TTWO more than one movie usually moves DIS.",
        ]
    )
    if selected_on_train:
        warnings.append("Best window selection used only events inside the train date range; holdout should be treated as the first real check.")

    return {
        "runId": run_id,
        "createdAt": utc_now_iso(),
        "status": "done",
        "strategy": {
            "name": getattr(strategy, "name", "mega_release_event_window"),
            "description": getattr(strategy, "description", "Mega-release event-window study"),
            "params": params,
        },
        "request": {
            "symbols": request.symbols,
            "strategy_name": request.strategy_name,
            "strategy_params": request.strategy_params,
            "start_date": request.start_date,
            "end_date": request.end_date,
            "benchmark_symbol": request.benchmark_symbol,
            "initial_capital": request.initial_capital,
            "rebalance_frequency": request.rebalance_frequency,
            "data_source": request.data_source,
            "max_gross_exposure": request.max_gross_exposure,
            "warmup_days": request.warmup_days,
            "notes": request.notes,
        },
        "audit": {
            "symbols_requested": getattr(audit, "symbols_requested", []),
            "symbols_loaded": getattr(audit, "symbols_loaded", []),
            "missing_symbols": getattr(audit, "missing_symbols", []),
            "start_date": getattr(audit, "start_date", request.start_date),
            "end_date": getattr(audit, "end_date", request.end_date),
            "warmup_start_date": getattr(audit, "warmup_start_date", request.start_date),
            "source": getattr(audit, "source", request.data_source),
            "api_calls": getattr(audit, "api_calls", 0),
            "cache_hits": getattr(audit, "cache_hits", 0),
            "pointInTimeBoundary": "event windows require knownDate <= entry date; optional train window selects hypotheses before holdout",
            "knownPrototypeLimits": [
                "Event calendar is user supplied in v0.",
                "No intraday trailer timestamp support yet; daily close data can miss same-day release timing.",
                "No shorting, options, borrow, or liquidity model in this event-study view.",
            ],
        },
        "metrics": metrics,
        "validation": {
            "protocol": {
                "train_start": request.validation.train_start,
                "train_end": request.validation.train_end,
                "test_start": request.validation.test_start,
                "test_end": request.validation.test_end,
                "holdout_locked": request.validation.holdout_locked,
            },
            "trainStats": performance_stats(train_curve) if train_curve else None,
            "holdoutStats": performance_stats(holdout_curve) if holdout_curve else None,
        },
        "equityCurve": equity_curve,
        "benchmarkCurve": benchmark_curve,
        "monthlyReturns": monthly_returns(equity_curve),
        "orders": orders[-500:],
        "weightsLog": [],
        "eventStudy": {
            "hypothesis": best_hypothesis,
            "events": event_rows,
            "skippedEvents": skipped_events,
            "bestWindowStats": diagnostics.get("bestWindowStats", [])[:80],
            "selectionWindowStats": selection_window_stats[:80],
            "intensityWindowStats": diagnostics.get("intensityWindowStats", [])[:80],
            "eventTypeStats": diagnostics.get("eventTypeStats", [])[:120],
            "bucketStats": diagnostics.get("bucketStats", []),
            "bucketByTypeStats": diagnostics.get("bucketByTypeStats", [])[:120],
            "spikeSummary": diagnostics.get("spikeSummary", []),
            "bestSpikeByEvent": diagnostics.get("bestSpikeByEvent", [])[:300],
            "sampleTrades": trade_records[:500],
            "paramsUsed": diagnostics.get("paramsUsed", {}),
        },
        "warnings": warnings,
    }

# -----------------------------------------------------------------------------
# Tradable event strategies.
# These are separate from the exploratory event-study above.  They produce real
# order rows with prices/shares/costs and a daily equity curve.
# -----------------------------------------------------------------------------

def _clamp_float(value: Any, default: float, low: float, high: float) -> float:
    x = _safe_float(value)
    if x is None:
        x = float(default)
    return max(float(low), min(float(high), float(x)))


def _median_or_none(values: List[float]) -> Optional[float]:
    return round(float(median(values)), 4) if values else None


def _avg_or_none(values: List[float]) -> Optional[float]:
    return round(float(sum(values) / len(values)), 4) if values else None


def _win_rate_or_none(values: List[float]) -> Optional[float]:
    return round(100.0 * sum(1 for x in values if x > 0) / len(values), 4) if values else None


def _date_pos_on_or_after(index: pd.DatetimeIndex, date_value: dt.date) -> Optional[int]:
    if index.empty:
        return None
    pos = int(index.searchsorted(pd.Timestamp(date_value), side="left"))
    return pos if 0 <= pos < len(index) else None


def _date_pos_on_or_before(index: pd.DatetimeIndex, date_value: dt.date) -> Optional[int]:
    if index.empty:
        return None
    pos = int(index.searchsorted(pd.Timestamp(date_value), side="right")) - 1
    return pos if 0 <= pos < len(index) else None


def _event_key(raw_event: Dict[str, Any], fallback_idx: int) -> str:
    candidate = raw_event.get("eventId") or raw_event.get("id") or raw_event.get("event_id")
    if candidate:
        return str(candidate)
    symbol = _clean_symbol(raw_event.get("symbol"))
    name = _event_label(raw_event).replace(" ", "_")[:40]
    date = str(raw_event.get("eventDate") or raw_event.get("date") or "unknown")[:10]
    return f"{symbol}_{date}_{name}_{fallback_idx}"


def _event_rows_from_params(
    params: Dict[str, Any],
    close: pd.DataFrame,
    request: Any,
    *,
    default_event_date_mode: str = "on_or_after",
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    events_raw = params.get("events") or []
    if not isinstance(events_raw, list) or not events_raw:
        raise ValueError("This event strategy requires strategy_params.events with symbol/eventDate rows.")

    event_date_mode = str(params.get("event_date_mode") or default_event_date_mode).strip()
    if event_date_mode not in {"on_or_after", "on_or_before"}:
        event_date_mode = default_event_date_mode

    min_materiality = _safe_float(params.get("min_materiality_score"))
    rows: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for idx, raw_event in enumerate(events_raw):
        if not isinstance(raw_event, dict):
            skipped.append({"event": raw_event, "reason": "Event row is not an object."})
            continue
        symbol = _clean_symbol(raw_event.get("symbol"))
        event_date = _parse_date(raw_event.get("eventDate") or raw_event.get("date"))
        known_date = _parse_date(raw_event.get("knownDate") or raw_event.get("announcementDate") or raw_event.get("known_date"))
        if not symbol or event_date is None:
            skipped.append({"event": raw_event, "reason": "Missing symbol or eventDate."})
            continue
        if symbol not in close.columns:
            skipped.append({"event": raw_event, "reason": f"No loaded price series for {symbol}."})
            continue
        materiality = _safe_float(raw_event.get("materialityScore") or raw_event.get("materiality_score"))
        if min_materiality is not None and materiality is not None and materiality < min_materiality:
            skipped.append({"event": raw_event, "reason": f"Materiality {materiality} below threshold {min_materiality}."})
            continue
        series = close[symbol].dropna().astype(float)
        if len(series) < 20:
            skipped.append({"event": raw_event, "reason": f"Sparse price series for {symbol}."})
            continue
        event_pos = _nearest_trading_pos(series.index, event_date, event_date_mode)
        if event_pos is None:
            skipped.append({"event": raw_event, "reason": "Event date is outside loaded price history."})
            continue
        known_pos = _date_pos_on_or_after(series.index, known_date) if known_date else None
        benchmark_series = _build_benchmark_series(close, request.benchmark_symbol, series.index)
        rows.append(
            {
                "key": _event_key(raw_event, idx),
                "raw": raw_event,
                "symbol": symbol,
                "series": series,
                "benchmarkSeries": benchmark_series,
                "eventDate": event_date,
                "eventPos": event_pos,
                "tradingDate": series.index[event_pos],
                "knownDate": known_date,
                "knownPos": known_pos,
                "eventName": _event_label(raw_event),
                "eventType": _event_type(raw_event),
                "materialityScore": materiality,
            }
        )
    return rows, skipped


def _validation_has_window(start: Optional[str], end: Optional[str]) -> bool:
    return bool(str(start or "").strip() or str(end or "").strip())


def _filter_records_by_event_date(records: List[Dict[str, Any]], start: Optional[str], end: Optional[str]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for record in records:
        d = str(record.get("eventDate") or record.get("entryDate") or record.get("date") or "")[:10]
        if not d:
            continue
        if start and d < start:
            continue
        if end and d > end:
            continue
        out.append(record)
    return out


def _known_eligible_pos(info: Dict[str, Any], series_len: int, known_lag: int) -> Optional[int]:
    known_pos = info.get("knownPos")
    if known_pos is None:
        return None
    return min(series_len - 1, int(known_pos) + max(0, int(known_lag)))


def _collect_event_diagnostics(event_infos: List[Dict[str, Any]], params: Dict[str, Any], request: Any) -> Dict[str, Any]:
    """Build the research tables for event-window and tradable event strategies.

    The returned rows deliberately separate exploratory price behavior from the
    actual trade simulation.  If require_known_date_before_entry=true, every
    tested entry/start date must be on or after knownDate + execution lag.
    """

    pre_windows = _as_int_list(params.get("pre_event_windows"), [1, 2, 3, 5, 10, 20, 30, 45, 60, 90])
    post_windows = _as_int_list(params.get("post_event_windows"), [1, 2, 3, 5, 10, 20, 30])
    entry_offsets = _as_offset_list(params.get("entry_offsets"), [-120, -90, -60, -45, -30, -20, -14, -10, -7, -5, -3, -2, -1], max_value=-1)
    exit_offsets = _as_offset_list(params.get("exit_offsets"), [-30, -20, -14, -10, -7, -5, -3, -2, -1, 0, 1, 2, 3, 5, 10, 20, 30], min_value=-120)
    spike_horizons = _as_int_list(params.get("spike_horizons"), [1, 3, 5, 10])
    scan_days_before = _safe_int(params.get("scan_days_before"), 120)
    min_events_per_window = max(1, _safe_int(params.get("min_events_per_window"), 1))
    require_known = bool(params.get("require_known_date_before_entry", True))
    known_lag = max(0, _safe_int(params.get("known_date_execution_lag_days"), 1))

    bucket_offsets = [
        (-120, -91),
        (-90, -61),
        (-60, -31),
        (-30, -15),
        (-14, -8),
        (-7, -4),
        (-3, -1),
        (0, 0),
        (1, 3),
        (4, 7),
        (8, 14),
        (15, 30),
    ]

    event_rows: List[Dict[str, Any]] = []
    trade_records: List[Dict[str, Any]] = []
    spike_records: List[Dict[str, Any]] = []
    bucket_records: List[Dict[str, Any]] = []
    skipped_lookahead_windows = 0

    for info in event_infos:
        series: pd.Series = info["series"]
        event_pos = int(info["eventPos"])
        event_name = str(info["eventName"])
        event_type = str(info["eventType"])
        symbol = str(info["symbol"])
        event_date_iso = info["eventDate"].isoformat()
        known_pos = info.get("knownPos")
        eligible_pos = _known_eligible_pos(info, len(series), known_lag) if require_known else None
        eligible_date = str(series.index[eligible_pos].date()) if eligible_pos is not None else None
        benchmark_series = info.get("benchmarkSeries")

        event_rows.append(
            {
                "symbol": symbol,
                "eventName": event_name,
                "eventType": event_type,
                "eventDate": event_date_iso,
                "tradingDate": str(info["tradingDate"].date()),
                "knownDate": info["knownDate"].isoformat() if info.get("knownDate") else None,
                "knownEligibleDate": eligible_date,
                "materialityScore": _round(info.get("materialityScore"), 2),
                "eventDayReturnPct": _round(_pct(series, event_pos - 1, event_pos) if event_pos > 0 else None),
                "nextDayReturnPct": _round(_pct(series, event_pos, event_pos + 1) if event_pos + 1 < len(series) else None),
                "priceOnEvent": _round(series.iloc[event_pos], 4),
            }
        )

        def entry_is_allowed(entry_pos: int) -> bool:
            nonlocal skipped_lookahead_windows
            if entry_pos < 0 or entry_pos >= len(series):
                return False
            if not require_known:
                return True
            if known_pos is None or eligible_pos is None:
                skipped_lookahead_windows += 1
                return False
            if entry_pos < eligible_pos:
                skipped_lookahead_windows += 1
                return False
            return True

        def append_trade(entry_offset: int, exit_offset: int, window_type: str) -> None:
            if entry_offset >= exit_offset:
                return
            entry_pos = event_pos + entry_offset
            exit_pos = event_pos + exit_offset
            if not entry_is_allowed(entry_pos):
                return
            ret = _pct(series, entry_pos, exit_pos)
            if ret is None:
                return
            bench_ret = _pct(benchmark_series, entry_pos, exit_pos) if benchmark_series is not None else None
            trade_records.append(
                {
                    "symbol": symbol,
                    "eventName": event_name,
                    "eventType": event_type,
                    "eventDate": event_date_iso,
                    "tradingDate": str(info["tradingDate"].date()),
                    "knownDate": info["knownDate"].isoformat() if info.get("knownDate") else None,
                    "knownEligibleDate": eligible_date,
                    "windowType": window_type,
                    "windowLabel": _window_label(entry_offset, exit_offset),
                    "entryOffset": entry_offset,
                    "exitOffset": exit_offset,
                    "entryDate": str(series.index[entry_pos].date()),
                    "exitDate": str(series.index[exit_pos].date()),
                    "entryPrice": _round(series.iloc[entry_pos], 6),
                    "exitPrice": _round(series.iloc[exit_pos], 6),
                    "returnPct": round(float(ret), 4),
                    "benchmarkReturnPct": _round(bench_ret),
                    "excessReturnPct": _round(ret - bench_ret if bench_ret is not None else None),
                    "materialityScore": _round(info.get("materialityScore"), 2),
                }
            )

        for window in pre_windows:
            append_trade(-window, 0, "pre_event_runup")
        for window in post_windows:
            append_trade(0, window, "post_event_drift")
        for entry_offset in entry_offsets:
            for exit_offset in exit_offsets:
                if entry_offset < exit_offset:
                    if exit_offset < 0:
                        window_type = "sell_before_event"
                    elif exit_offset == 0:
                        window_type = "sell_on_event"
                    else:
                        window_type = "hold_after_event"
                    append_trade(entry_offset, exit_offset, window_type)

        for horizon in spike_horizons:
            best: Optional[Dict[str, Any]] = None
            start_min = max(0, event_pos - max(1, scan_days_before))
            start_max = event_pos - horizon
            for start_pos in range(start_min, start_max + 1):
                if not entry_is_allowed(start_pos):
                    continue
                end_pos = start_pos + horizon
                ret = _pct(series, start_pos, end_pos)
                if ret is None:
                    continue
                if best is None or ret > best["returnPct"]:
                    best = {
                        "symbol": symbol,
                        "eventName": event_name,
                        "eventType": event_type,
                        "eventDate": event_date_iso,
                        "horizonDays": horizon,
                        "startDate": str(series.index[start_pos].date()),
                        "endDate": str(series.index[end_pos].date()),
                        "daysBeforeStart": int(event_pos - start_pos),
                        "daysBeforeEnd": int(event_pos - end_pos),
                        "returnPct": round(float(ret), 4),
                    }
            if best is not None:
                spike_records.append(best)

        for start_offset, end_offset in bucket_offsets:
            if start_offset == 0 and end_offset == 0:
                if event_pos <= 0:
                    continue
                start_pos = event_pos - 1
                end_pos = event_pos
            else:
                start_pos = event_pos + start_offset
                end_pos = event_pos + end_offset
            if not entry_is_allowed(start_pos):
                continue
            ret = _pct(series, start_pos, end_pos)
            if ret is None:
                continue
            bench_ret = _pct(benchmark_series, start_pos, end_pos) if benchmark_series is not None else None
            bucket_records.append(
                {
                    "symbol": symbol,
                    "eventName": event_name,
                    "eventType": event_type,
                    "eventDate": event_date_iso,
                    "bucket": _bucket_label(start_offset, end_offset),
                    "startOffset": start_offset,
                    "endOffset": end_offset,
                    "returnPct": round(float(ret), 4),
                    "benchmarkReturnPct": _round(bench_ret),
                    "excessReturnPct": _round(ret - bench_ret if bench_ret is not None else None),
                }
            )

    best_window_stats = _summarize(trade_records, ["windowType", "windowLabel", "entryOffset", "exitOffset"], min_events_per_window)
    intensity_window_stats = sorted(
        best_window_stats,
        key=lambda x: (x.get("avgReturnPerDayPct") if x.get("avgReturnPerDayPct") is not None else -999999),
        reverse=True,
    )
    event_type_stats = _summarize(trade_records, ["eventType", "windowType", "windowLabel"], min_events_per_window)
    bucket_stats = _summarize(bucket_records, ["bucket", "startOffset", "endOffset"], min_events_per_window)
    bucket_by_type_stats = _summarize(bucket_records, ["eventType", "bucket", "startOffset", "endOffset"], min_events_per_window)

    spike_summary: List[Dict[str, Any]] = []
    for horizon in spike_horizons:
        rows = [x for x in spike_records if x.get("horizonDays") == horizon]
        if len(rows) < min_events_per_window:
            continue
        returns = [float(x["returnPct"]) for x in rows]
        starts = [float(x["daysBeforeStart"]) for x in rows]
        ends = [float(x["daysBeforeEnd"]) for x in rows]
        spike_summary.append(
            {
                "horizonDays": horizon,
                "count": len(rows),
                "avgBestSpikeReturnPct": round(sum(returns) / len(returns), 4),
                "medianBestSpikeReturnPct": round(float(median(returns)), 4),
                "avgDaysBeforeStart": round(sum(starts) / len(starts), 2),
                "medianDaysBeforeStart": round(float(median(starts)), 2),
                "avgDaysBeforeEnd": round(sum(ends) / len(ends), 2),
                "medianDaysBeforeEnd": round(float(median(ends)), 2),
            }
        )
    spike_summary.sort(key=lambda x: x.get("avgBestSpikeReturnPct", -999999), reverse=True)

    return {
        "events": event_rows,
        "tradeRecords": trade_records,
        "bestWindowStats": best_window_stats,
        "intensityWindowStats": intensity_window_stats,
        "eventTypeStats": event_type_stats,
        "bucketStats": bucket_stats,
        "bucketByTypeStats": bucket_by_type_stats,
        "spikeSummary": spike_summary,
        "bestSpikeByEvent": spike_records,
        "paramsUsed": {
            "pre_event_windows": pre_windows,
            "post_event_windows": post_windows,
            "entry_offsets": entry_offsets,
            "exit_offsets": exit_offsets,
            "spike_horizons": spike_horizons,
            "scan_days_before": scan_days_before,
            "min_events_per_window": min_events_per_window,
            "require_known_date_before_entry": require_known,
            "known_date_execution_lag_days": known_lag,
            "skipped_lookahead_windows": skipped_lookahead_windows,
        },
    }


def _benchmark_curve_for_request(close: pd.DataFrame, request: Any) -> List[Dict[str, Any]]:
    benchmark_symbol = _clean_symbol(request.benchmark_symbol)
    if benchmark_symbol not in close.columns:
        return []
    bench = close.loc[(close.index >= pd.Timestamp(request.start_date)) & (close.index <= pd.Timestamp(request.end_date)), benchmark_symbol].dropna()
    if bench.empty:
        return []
    base = float(bench.iloc[0])
    if base <= 0:
        return []
    return [
        {"date": str(idx.date()), "equity": round(float(request.initial_capital) * float(price) / base, 4)}
        for idx, price in bench.items()
    ]


def _order_budget(cash: float, requested_notional: float, proportional_cost: float, commission: float) -> float:
    requested_notional = max(0.0, float(requested_notional))
    if requested_notional <= 0 or cash <= commission:
        return 0.0
    affordable = (cash - commission) / (1.0 + proportional_cost)
    return max(0.0, min(requested_notional, affordable))


def _event_summary_stats(trades: List[Dict[str, Any]], window_type: str, window_label: str) -> List[Dict[str, Any]]:
    returns = [float(x["returnPct"]) for x in trades if _safe_float(x.get("returnPct")) is not None]
    excess = [float(x["excessReturnPct"]) for x in trades if _safe_float(x.get("excessReturnPct")) is not None]
    if not returns:
        return []
    return [
        {
            "windowType": window_type,
            "windowLabel": window_label,
            "count": len(returns),
            "avgReturnPct": _avg_or_none(returns),
            "medianReturnPct": _median_or_none(returns),
            "winRatePct": _win_rate_or_none(returns),
            "bestReturnPct": round(max(returns), 4),
            "worstReturnPct": round(min(returns), 4),
            "avgExcessReturnPct": _avg_or_none(excess) if excess else None,
        }
    ]


def _build_event_result(
    *,
    run_id: str,
    request: Any,
    strategy: Any,
    params: Dict[str, Any],
    close: pd.DataFrame,
    audit: Any,
    equity_curve: List[Dict[str, Any]],
    orders: List[Dict[str, Any]],
    trade_rows: List[Dict[str, Any]],
    event_rows: List[Dict[str, Any]],
    skipped_events: List[Dict[str, Any]],
    hypothesis: str,
    window_type: str,
    window_label: str,
    total_costs: float,
    total_turnover: float,
    extra_metrics: Optional[Dict[str, Any]] = None,
    extra_event_study: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    benchmark_curve = _benchmark_curve_for_request(close, request)
    benchmark_stats = performance_stats(benchmark_curve)
    stats = performance_stats(equity_curve)
    train_curve = split_equity(equity_curve, request.validation.train_start, request.validation.train_end) if _validation_has_window(request.validation.train_start, request.validation.train_end) else []
    test_curve = split_equity(equity_curve, request.validation.test_start, request.validation.test_end) if _validation_has_window(request.validation.test_start, request.validation.test_end) else []
    summary = _event_summary_stats(trade_rows, window_type, window_label)
    returns = [float(x["returnPct"]) for x in trade_rows if _safe_float(x.get("returnPct")) is not None]
    benchmark_symbol = _clean_symbol(request.benchmark_symbol)

    warnings = list(getattr(audit, "warnings", []) or [])
    warnings.extend(
        [
            "Event strategies execute at daily adjusted close. Intraday spikes and gap fills are not modeled yet.",
            "Event rows must be historically knowable by the entry date. Include knownDate for each row to avoid lookahead.",
            "User-supplied event calendars are not survivorship-safe unless you include failures and ignored events too.",
        ]
    )

    metrics = {
        **stats,
        "benchmarkSymbol": benchmark_symbol,
        "benchmarkTotalReturnPct": benchmark_stats.get("totalReturnPct"),
        "excessTotalReturnPct": round((stats.get("totalReturnPct") or 0) - (benchmark_stats.get("totalReturnPct") or 0), 4),
        "eventsAnalyzed": len(event_rows),
        "trades": len(trade_rows),
        "avgTradeReturnPct": _avg_or_none(returns),
        "medianTradeReturnPct": _median_or_none(returns),
        "winRatePct": _win_rate_or_none(returns),
        "bestAvgReturnPct": summary[0].get("avgReturnPct") if summary else None,
        "bestMedianReturnPct": summary[0].get("medianReturnPct") if summary else None,
        "bestWinRatePct": summary[0].get("winRatePct") if summary else None,
        "bestWindow": window_label,
        "bestWindowType": window_type,
        "avgBestSpikeDaysBefore": None,
        "totalCosts": round(float(total_costs), 4),
        "orders": len(orders),
        "turnover": round(float(total_turnover), 6),
    }
    if extra_metrics:
        metrics.update(extra_metrics)

    return {
        "runId": run_id,
        "createdAt": utc_now_iso(),
        "status": "done",
        "strategy": {
            "name": getattr(strategy, "name", "event_strategy"),
            "description": getattr(strategy, "description", "Event strategy"),
            "params": params,
        },
        "request": {
            "symbols": request.symbols,
            "strategy_name": request.strategy_name,
            "strategy_params": request.strategy_params,
            "start_date": request.start_date,
            "end_date": request.end_date,
            "benchmark_symbol": request.benchmark_symbol,
            "initial_capital": request.initial_capital,
            "rebalance_frequency": request.rebalance_frequency,
            "data_source": request.data_source,
            "max_gross_exposure": request.max_gross_exposure,
            "warmup_days": request.warmup_days,
            "notes": request.notes,
        },
        "audit": {
            "symbols_requested": getattr(audit, "symbols_requested", []),
            "symbols_loaded": getattr(audit, "symbols_loaded", []),
            "missing_symbols": getattr(audit, "missing_symbols", []),
            "start_date": getattr(audit, "start_date", request.start_date),
            "end_date": getattr(audit, "end_date", request.end_date),
            "warmup_start_date": getattr(audit, "warmup_start_date", request.start_date),
            "source": getattr(audit, "source", request.data_source),
            "api_calls": getattr(audit, "api_calls", 0),
            "cache_hits": getattr(audit, "cache_hits", 0),
            "pointInTimeBoundary": "event rows require knownDate <= entry date; orders execute at event-relative adjusted closes",
            "knownPrototypeLimits": [
                "Event calendar is user supplied in v0.",
                "Daily close data can miss intraday confusion/release spikes.",
                "No shorting, options, liquidity, tax, or partial-fill model yet.",
            ],
        },
        "metrics": metrics,
        "validation": {
            "protocol": {
                "train_start": request.validation.train_start,
                "train_end": request.validation.train_end,
                "test_start": request.validation.test_start,
                "test_end": request.validation.test_end,
                "holdout_locked": request.validation.holdout_locked,
            },
            "trainStats": performance_stats(train_curve) if train_curve else None,
            "holdoutStats": performance_stats(test_curve) if test_curve else None,
        },
        "equityCurve": equity_curve,
        "benchmarkCurve": benchmark_curve,
        "monthlyReturns": monthly_returns(equity_curve),
        "orders": orders[-500:],
        "weightsLog": [],
        "eventStudy": {
            "hypothesis": hypothesis,
            "events": event_rows,
            "skippedEvents": skipped_events,
            "bestWindowStats": summary,
            "intensityWindowStats": [],
            "eventTypeStats": _summarize(trade_rows, ["eventType", "windowType", "windowLabel"], 1),
            "bucketStats": [],
            "bucketByTypeStats": [],
            "spikeSummary": [],
            "bestSpikeByEvent": [],
            "sampleTrades": trade_rows[:500],
            "paramsUsed": params,
            **(extra_event_study or {}),
        },
        "warnings": warnings,
    }


def run_mistaken_ticker_day_before_after(
    *,
    run_id: str,
    request: Any,
    strategy: Any,
    params: Dict[str, Any],
    close: pd.DataFrame,
    audit: Any,
) -> Dict[str, Any]:
    """Buy the mistaken/confused ticker at T-1 close and sell at T+1 close."""
    event_infos, skipped_events = _event_rows_from_params(params, close, request)
    entry_offset = _safe_int(params.get("entry_offset"), -1)
    exit_offset = _safe_int(params.get("exit_offset"), 1)
    if entry_offset >= exit_offset:
        raise ValueError("entry_offset must be less than exit_offset.")

    allocation_pct = _clamp_float(params.get("allocation_pct"), 1.0, 0.0, 1.0)
    require_known = bool(params.get("require_known_date_before_entry", True))
    min_order_value = max(0.0, float(params.get("min_order_value") or 25.0))
    max_gross = max(0.0, float(request.max_gross_exposure or 1.0))
    cost_model = request.cost_model
    sim_close = close.loc[(close.index >= pd.Timestamp(request.start_date)) & (close.index <= pd.Timestamp(request.end_date))]
    if len(sim_close) < 2:
        raise RuntimeError("Not enough trading days in the selected backtest range.")

    plans: List[Dict[str, Any]] = []
    event_rows: List[Dict[str, Any]] = []
    for info in event_infos:
        series = info["series"]
        event_pos = int(info["eventPos"])
        entry_pos = event_pos + entry_offset
        exit_pos = event_pos + exit_offset
        if entry_pos < 0 or exit_pos >= len(series):
            skipped_events.append({"symbol": info["symbol"], "eventName": info["eventName"], "reason": "Entry/exit window is outside price history."})
            continue
        if require_known:
            known_pos = info.get("knownPos")
            if known_pos is None:
                skipped_events.append({"symbol": info["symbol"], "eventName": info["eventName"], "reason": "Missing knownDate while require_known_date_before_entry=true."})
                continue
            if int(known_pos) > entry_pos:
                skipped_events.append({"symbol": info["symbol"], "eventName": info["eventName"], "reason": "knownDate is after the T-1 entry date, so this would be lookahead."})
                continue
        entry_date = series.index[entry_pos]
        exit_date = series.index[exit_pos]
        if entry_date < sim_close.index[0] or exit_date > sim_close.index[-1]:
            skipped_events.append({"symbol": info["symbol"], "eventName": info["eventName"], "reason": "Entry/exit is outside selected start/end range."})
            continue
        entry_price = _safe_float(series.iloc[entry_pos])
        exit_price = _safe_float(series.iloc[exit_pos])
        if entry_price is None or exit_price is None or entry_price <= 0 or exit_price <= 0:
            skipped_events.append({"symbol": info["symbol"], "eventName": info["eventName"], "reason": "Missing entry or exit price."})
            continue
        plan = {
            **info,
            "entryPos": entry_pos,
            "exitPos": exit_pos,
            "entryDate": entry_date,
            "exitDate": exit_date,
            "entryPrice": entry_price,
            "exitPrice": exit_price,
        }
        plans.append(plan)
        prev_return = _pct(series, event_pos - 1, event_pos) if event_pos > 0 else None
        next_return = _pct(series, event_pos, event_pos + 1) if event_pos + 1 < len(series) else None
        event_rows.append(
            {
                "symbol": info["symbol"],
                "eventType": info["eventType"],
                "eventName": info["eventName"],
                "eventDate": info["eventDate"].isoformat(),
                "tradingDate": str(info["tradingDate"].date()),
                "knownDate": info["knownDate"].isoformat() if info.get("knownDate") else None,
                "entryDate": str(entry_date.date()),
                "exitDate": str(exit_date.date()),
                "entryPrice": round(float(entry_price), 6),
                "exitPrice": round(float(exit_price), 6),
                "eventDayReturnPct": _round(prev_return),
                "nextDayReturnPct": _round(next_return),
                "materialityScore": _round(info.get("materialityScore"), 2),
            }
        )

    if not plans:
        reasons = "; ".join(str(x.get("reason")) for x in skipped_events[:8])
        raise RuntimeError(f"No mistaken-ticker events could be traded. {reasons}")

    entries_by_date: Dict[pd.Timestamp, List[Dict[str, Any]]] = {}
    exits_by_date: Dict[pd.Timestamp, List[Dict[str, Any]]] = {}
    for plan in plans:
        entries_by_date.setdefault(plan["entryDate"], []).append(plan)
        exits_by_date.setdefault(plan["exitDate"], []).append(plan)

    cash = float(request.initial_capital)
    lots: Dict[str, Dict[str, Any]] = {}
    orders: List[Dict[str, Any]] = []
    trade_rows: List[Dict[str, Any]] = []
    equity_curve: List[Dict[str, Any]] = []
    total_costs = 0.0
    total_turnover = 0.0

    def current_equity(prices_today: pd.Series) -> float:
        exposure = 0.0
        for lot in lots.values():
            price = prices_today.get(lot["symbol"])
            if price is not None and not pd.isna(price):
                exposure += float(lot["shares"]) * float(price)
        return cash + exposure

    def current_exposure(prices_today: pd.Series) -> float:
        out = 0.0
        for lot in lots.values():
            price = prices_today.get(lot["symbol"])
            if price is not None and not pd.isna(price):
                out += abs(float(lot["shares"]) * float(price))
        return out

    trade_symbols = sorted({p["symbol"] for p in plans})
    for date in sim_close.index:
        prices_today = sim_close.loc[date, trade_symbols].dropna()
        if prices_today.empty:
            continue

        for plan in exits_by_date.get(date, []):
            key = plan["key"]
            lot = lots.pop(key, None)
            if not lot:
                continue
            price = _safe_float(prices_today.get(plan["symbol"]))
            if price is None or price <= 0:
                continue
            gross_proceeds = float(lot["shares"]) * price
            trade_cost = abs(gross_proceeds) * cost_model.proportional_cost + cost_model.commission_per_order
            cash += gross_proceeds - trade_cost
            total_costs += trade_cost
            total_turnover += abs(gross_proceeds) / max(1.0, current_equity(prices_today))
            net_pnl = gross_proceeds - float(lot["buyNotional"]) - float(lot["buyCosts"]) - trade_cost
            ret_pct = 100.0 * net_pnl / max(1e-9, float(lot["buyNotional"]))
            bench_ret = _pct(plan.get("benchmarkSeries"), int(plan["entryPos"]), int(plan["exitPos"])) if plan.get("benchmarkSeries") is not None else None
            trade_rows.append(
                {
                    "symbol": plan["symbol"],
                    "eventType": plan["eventType"],
                    "eventName": plan["eventName"],
                    "eventDate": plan["eventDate"].isoformat(),
                    "windowType": "mistaken_ticker_day_trade",
                    "windowLabel": _window_label(entry_offset, exit_offset),
                    "entryDate": str(plan["entryDate"].date()),
                    "exitDate": str(plan["exitDate"].date()),
                    "entryPrice": round(float(lot["avgPrice"]), 6),
                    "exitPrice": round(float(price), 6),
                    "buyNotional": round(float(lot["buyNotional"]), 2),
                    "sellNotional": round(float(gross_proceeds), 2),
                    "returnPct": round(float(ret_pct), 4),
                    "benchmarkReturnPct": _round(bench_ret),
                    "excessReturnPct": _round(ret_pct - bench_ret if bench_ret is not None else None),
                    "materialityScore": _round(plan.get("materialityScore"), 2),
                }
            )
            orders.append(
                {
                    "date": str(date.date()),
                    "signalDate": str(plan["entryDate"].date()),
                    "symbol": plan["symbol"],
                    "price": round(float(price), 6),
                    "deltaShares": round(-float(lot["shares"]), 6),
                    "notional": round(-float(gross_proceeds), 2),
                    "cost": round(float(trade_cost), 4),
                    "targetWeight": 0.0,
                    "boundary": "mistaken_ticker_exit_t_plus_1_close",
                    "eventName": plan["eventName"],
                }
            )

        for plan in entries_by_date.get(date, []):
            price = _safe_float(prices_today.get(plan["symbol"]))
            if price is None or price <= 0:
                continue
            equity = current_equity(prices_today)
            exposure_room = max(0.0, equity * max_gross - current_exposure(prices_today))
            requested_notional = min(equity * allocation_pct, exposure_room)
            buy_notional = _order_budget(cash, requested_notional, cost_model.proportional_cost, cost_model.commission_per_order)
            if buy_notional < min_order_value:
                skipped_events.append({"symbol": plan["symbol"], "eventName": plan["eventName"], "reason": "Not enough cash/exposure room for minimum order."})
                continue
            trade_cost = buy_notional * cost_model.proportional_cost + cost_model.commission_per_order
            shares = buy_notional / price
            cash -= buy_notional + trade_cost
            total_costs += trade_cost
            total_turnover += abs(buy_notional) / max(1.0, equity)
            lots[plan["key"]] = {
                "symbol": plan["symbol"],
                "shares": shares,
                "buyNotional": buy_notional,
                "buyCosts": trade_cost,
                "avgPrice": price,
            }
            orders.append(
                {
                    "date": str(date.date()),
                    "signalDate": str(date.date()),
                    "symbol": plan["symbol"],
                    "price": round(float(price), 6),
                    "deltaShares": round(float(shares), 6),
                    "notional": round(float(buy_notional), 2),
                    "cost": round(float(trade_cost), 4),
                    "targetWeight": round(float(allocation_pct), 6),
                    "boundary": "mistaken_ticker_buy_t_minus_1_close",
                    "eventName": plan["eventName"],
                }
            )

        equity = current_equity(prices_today)
        gross = current_exposure(prices_today) / max(1.0, equity)
        equity_curve.append({"date": str(date.date()), "equity": round(float(equity), 4), "cash": round(float(cash), 4), "grossExposure": round(float(gross), 6)})

    hypothesis = (
        f"Mistaken ticker test: buy the confused ticker at {_offset_label(entry_offset)} close and sell at "
        f"{_offset_label(exit_offset)} close. This run traded {len(trade_rows)} completed event(s)."
    )
    return _build_event_result(
        run_id=run_id,
        request=request,
        strategy=strategy,
        params=params,
        close=close,
        audit=audit,
        equity_curve=equity_curve,
        orders=orders,
        trade_rows=trade_rows,
        event_rows=event_rows,
        skipped_events=skipped_events,
        hypothesis=hypothesis,
        window_type="mistaken_ticker_day_trade",
        window_label=_window_label(entry_offset, exit_offset),
        total_costs=total_costs,
        total_turnover=total_turnover,
    )



def run_mega_release_accumulate_down(
    *,
    run_id: str,
    request: Any,
    strategy: Any,
    params: Dict[str, Any],
    close: pd.DataFrame,
    audit: Any,
) -> Dict[str, Any]:
    """Accumulate into a known release-cycle hype window, then exit before release risk.

    This is the tradable version of the user's idea:
    - initial entry months before the release/event,
    - limited fixed-dollar adds on controlled drawdowns,
    - no averaging down into obviously broken relative-strength moves,
    - optional profit/stop exits generated from close-to-close signals,
    - default scheduled exit before the release rather than after it.
    """
    event_infos, skipped_events = _event_rows_from_params(params, close, request)

    initial_entry_offset = _safe_int(params.get("initial_entry_offset"), -120)
    exit_offset = _safe_int(params.get("exit_offset"), -45)
    force_pre_event_exit = bool(params.get("force_pre_event_exit", True))
    if force_pre_event_exit and exit_offset >= 0:
        exit_offset = -45

    stop_buy_offset = _safe_int(params.get("stop_new_buys_offset"), -60)
    known_lag = max(0, _safe_int(params.get("known_date_execution_lag_days"), 1))
    require_known = bool(params.get("require_known_date_before_entry", True))
    buy_amount_raw = _safe_float(params.get("buy_amount"))
    buy_pct = _clamp_float(params.get("buy_pct_of_equity"), 0.10, 0.0, 1.0)
    max_event_cap_raw = _safe_float(params.get("max_event_cap"))
    max_event_cap_pct = _clamp_float(params.get("max_event_cap_pct_of_equity"), 0.30, 0.0, 1.0)
    dip_trigger_pct = max(0.0, float(params.get("dip_trigger_pct") or 5.0))
    min_days_between_buys = max(1, _safe_int(params.get("min_days_between_buys"), 5))
    max_buys_per_event = max(1, _safe_int(params.get("max_buys_per_event"), 3))
    max_drawdown_from_first_buy_pct = max(0.0, float(params.get("max_drawdown_from_first_buy_pct") or 20.0))
    max_underperformance_vs_benchmark_pct = max(0.0, float(params.get("max_underperformance_vs_benchmark_pct") or 12.0))
    take_profit_pct = max(0.0, float(params.get("take_profit_pct") or 0.0))
    stop_loss_pct = max(0.0, float(params.get("stop_loss_pct") or 0.0))
    min_order_value = max(0.0, float(params.get("min_order_value") or 25.0))
    max_gross = max(0.0, float(request.max_gross_exposure or 1.0))
    cost_model = request.cost_model

    if initial_entry_offset >= exit_offset:
        raise ValueError("initial_entry_offset must be less than exit_offset.")

    # Optional timing selection: choose a pre-release exit from event-study rows.
    # Use train dates when supplied; otherwise this is in-sample and is marked in warnings.
    auto_select_exit = bool(params.get("auto_select_exit_offset", False))
    selection_window_stats: List[Dict[str, Any]] = []
    selected_exit_source = "fixed_param"
    selected_exit_metric = str(params.get("selection_metric") or "avgExcessReturnPct")
    candidate_exit_offsets = _as_offset_list(
        params.get("candidate_exit_offsets"),
        [-70, -60, -55, -50, -45, -40, -35, -30, -25, -20],
        min_value=-240,
        max_value=-1,
    )
    min_events_per_window = max(1, _safe_int(params.get("min_events_per_window"), 2))
    if auto_select_exit:
        selection_params = {
            **params,
            "entry_offsets": [initial_entry_offset],
            "exit_offsets": candidate_exit_offsets,
            "min_events_per_window": min_events_per_window,
        }
        selection_records = _collect_event_diagnostics(event_infos, selection_params, request).get("tradeRecords", [])
        if _validation_has_window(request.validation.train_start, request.validation.train_end):
            selection_records = _filter_records_by_event_date(selection_records, request.validation.train_start, request.validation.train_end)
            selected_exit_source = "train_window"
        else:
            selected_exit_source = "full_sample_in_sample"
        selection_window_stats = [
            row for row in _summarize(selection_records, ["windowType", "windowLabel", "entryOffset", "exitOffset"], min_events_per_window)
            if row.get("windowType") == "sell_before_event" and int(row.get("entryOffset") or 0) == int(initial_entry_offset)
        ]

        def selection_score(row: Dict[str, Any]) -> float:
            preferred = _safe_float(row.get(selected_exit_metric))
            if preferred is not None:
                return preferred
            excess = _safe_float(row.get("avgExcessReturnPct"))
            if excess is not None:
                return excess
            raw = _safe_float(row.get("avgReturnPct"))
            return raw if raw is not None else -999999.0

        if selection_window_stats:
            chosen = max(selection_window_stats, key=selection_score)
            chosen_exit = _safe_int(chosen.get("exitOffset"), exit_offset)
            if chosen_exit < 0 and initial_entry_offset < chosen_exit:
                exit_offset = chosen_exit

    # Make the selected/fixed value visible to the frontend and saved run.
    params = {
        **params,
        "initial_entry_offset": initial_entry_offset,
        "exit_offset": exit_offset,
        "stop_new_buys_offset": stop_buy_offset,
        "selected_exit_source": selected_exit_source,
    }

    sim_close = close.loc[(close.index >= pd.Timestamp(request.start_date)) & (close.index <= pd.Timestamp(request.end_date))]
    if len(sim_close) < 2:
        raise RuntimeError("Not enough trading days in the selected backtest range.")

    plans: List[Dict[str, Any]] = []
    event_rows: List[Dict[str, Any]] = []
    for info in event_infos:
        series = info["series"]
        event_pos = int(info["eventPos"])
        raw_entry_pos = event_pos + initial_entry_offset
        exit_pos = event_pos + exit_offset
        stop_buy_pos = event_pos + stop_buy_offset
        if exit_pos <= 0 or exit_pos >= len(series):
            skipped_events.append({"symbol": info["symbol"], "eventName": info["eventName"], "reason": "Pre-release exit date is outside price history."})
            continue
        if raw_entry_pos < 0:
            raw_entry_pos = 0
        entry_pos = raw_entry_pos
        if require_known:
            known_pos = info.get("knownPos")
            if known_pos is None:
                skipped_events.append({"symbol": info["symbol"], "eventName": info["eventName"], "reason": "Missing knownDate while require_known_date_before_entry=true."})
                continue
            entry_pos = max(entry_pos, min(len(series) - 1, int(known_pos) + known_lag))
        if entry_pos >= exit_pos:
            skipped_events.append({"symbol": info["symbol"], "eventName": info["eventName"], "reason": "Known date / entry date is not before the pre-release exit date."})
            continue
        entry_date = series.index[entry_pos]
        exit_date = series.index[exit_pos]
        if entry_date < sim_close.index[0] or exit_date > sim_close.index[-1]:
            skipped_events.append({"symbol": info["symbol"], "eventName": info["eventName"], "reason": "Entry/exit is outside selected start/end range."})
            continue
        entry_price = _safe_float(series.iloc[entry_pos])
        exit_price = _safe_float(series.iloc[exit_pos])
        if entry_price is None or exit_price is None or entry_price <= 0 or exit_price <= 0:
            skipped_events.append({"symbol": info["symbol"], "eventName": info["eventName"], "reason": "Missing entry or exit price."})
            continue
        stop_buy_pos = max(entry_pos, min(stop_buy_pos, exit_pos - 1))
        plan = {
            **info,
            "entryPos": entry_pos,
            "exitPos": exit_pos,
            "stopBuyPos": stop_buy_pos,
            "entryDate": entry_date,
            "exitDate": exit_date,
            "entryPrice": entry_price,
            "exitPrice": exit_price,
        }
        plans.append(plan)
        event_rows.append(
            {
                "symbol": info["symbol"],
                "eventType": info["eventType"],
                "eventName": info["eventName"],
                "eventDate": info["eventDate"].isoformat(),
                "tradingDate": str(info["tradingDate"].date()),
                "knownDate": info["knownDate"].isoformat() if info.get("knownDate") else None,
                "entryDate": str(entry_date.date()),
                "exitDate": str(exit_date.date()),
                "plannedEntryOffset": int(initial_entry_offset),
                "actualEntryOffset": int(entry_pos) - int(event_pos),
                "plannedExitOffset": int(exit_offset),
                "stopNewBuysOffset": int(stop_buy_pos) - int(event_pos),
                "knownDateDelayedEntry": bool(entry_pos != raw_entry_pos),
                "entryPrice": round(float(entry_price), 6),
                "exitPrice": round(float(exit_price), 6),
                "eventDayReturnPct": _round(_pct(series, event_pos - 1, event_pos) if event_pos > 0 else None),
                "nextDayReturnPct": _round(_pct(series, event_pos, event_pos + 1) if event_pos + 1 < len(series) else None),
                "materialityScore": _round(info.get("materialityScore"), 2),
            }
        )

    if not plans:
        reasons = "; ".join(str(x.get("reason")) for x in skipped_events[:8])
        raise RuntimeError(f"No mega-release hype-harvest events could be traded. {reasons}")

    planned_exits_by_date: Dict[pd.Timestamp, List[Dict[str, Any]]] = {}
    for plan in plans:
        planned_exits_by_date.setdefault(plan["exitDate"], []).append(plan)

    cash = float(request.initial_capital)
    lots: Dict[str, Dict[str, Any]] = {}
    closed_keys: set[str] = set()
    orders: List[Dict[str, Any]] = []
    trade_rows: List[Dict[str, Any]] = []
    equity_curve: List[Dict[str, Any]] = []
    total_costs = 0.0
    total_turnover = 0.0
    trade_symbols = sorted({p["symbol"] for p in plans})

    def current_equity(prices_today: pd.Series) -> float:
        exposure = 0.0
        for lot in lots.values():
            price = prices_today.get(lot["symbol"])
            if price is not None and not pd.isna(price):
                exposure += float(lot["shares"]) * float(price)
        return cash + exposure

    def current_exposure(prices_today: pd.Series) -> float:
        out = 0.0
        for lot in lots.values():
            price = prices_today.get(lot["symbol"])
            if price is not None and not pd.isna(price):
                out += abs(float(lot["shares"]) * float(price))
        return out

    def buy_for_plan(plan: Dict[str, Any], date: pd.Timestamp, prices_today: pd.Series, reason: str, signal_date: Optional[pd.Timestamp] = None) -> None:
        nonlocal cash, total_costs, total_turnover
        if plan["key"] in closed_keys:
            return
        price = _safe_float(prices_today.get(plan["symbol"]))
        if price is None or price <= 0:
            return
        equity = current_equity(prices_today)
        lot = lots.get(plan["key"])
        invested_so_far = float(lot.get("buyNotional", 0.0)) if lot else 0.0
        if lot and int(lot.get("buyCount") or 0) >= max_buys_per_event:
            return
        per_event_cap = max_event_cap_raw if max_event_cap_raw is not None else equity * max_event_cap_pct
        remaining_event_room = max(0.0, float(per_event_cap) - invested_so_far)
        fixed_amount = buy_amount_raw if buy_amount_raw is not None else equity * buy_pct
        exposure_room = max(0.0, equity * max_gross - current_exposure(prices_today))
        requested_notional = min(float(fixed_amount), remaining_event_room, exposure_room)
        buy_notional = _order_budget(cash, requested_notional, cost_model.proportional_cost, cost_model.commission_per_order)
        if buy_notional < min_order_value:
            return
        trade_cost = buy_notional * cost_model.proportional_cost + cost_model.commission_per_order
        shares = buy_notional / price
        cash -= buy_notional + trade_cost
        total_costs += trade_cost
        total_turnover += abs(buy_notional) / max(1.0, equity)
        current_pos = int(plan["series"].index.get_loc(date))
        if lot:
            lot["shares"] += shares
            lot["buyNotional"] += buy_notional
            lot["buyCosts"] += trade_cost
            lot["buyCount"] += 1
            lot["lastBuyPos"] = current_pos
            lot["lastBuyDate"] = date
            lot["avgPrice"] = lot["buyNotional"] / lot["shares"] if lot["shares"] > 0 else price
        else:
            lots[plan["key"]] = {
                "symbol": plan["symbol"],
                "shares": shares,
                "buyNotional": buy_notional,
                "buyCosts": trade_cost,
                "buyCount": 1,
                "firstBuyDate": date,
                "firstBuyPrice": price,
                "lastBuyDate": date,
                "lastBuyPos": current_pos,
                "avgPrice": price,
            }
        next_lot = lots[plan["key"]]
        orders.append(
            {
                "date": str(date.date()),
                "signalDate": str((signal_date or date).date()),
                "symbol": plan["symbol"],
                "price": round(float(price), 6),
                "deltaShares": round(float(shares), 6),
                "notional": round(float(buy_notional), 2),
                "cost": round(float(trade_cost), 4),
                "targetWeight": round(float(current_exposure(prices_today) / max(1.0, current_equity(prices_today))), 6),
                "boundary": f"mega_release_{reason}",
                "eventName": plan["eventName"],
                "avgCostAfter": round(float(next_lot["avgPrice"]), 6),
                "buyCount": int(next_lot["buyCount"]),
            }
        )

    def exit_for_plan(plan: Dict[str, Any], date: pd.Timestamp, prices_today: pd.Series, reason: str, signal_date: Optional[pd.Timestamp] = None) -> None:
        nonlocal cash, total_costs, total_turnover
        key = plan["key"]
        lot = lots.get(key)
        if not lot:
            return
        price = _safe_float(prices_today.get(plan["symbol"]))
        if price is None or price <= 0:
            return
        lots.pop(key, None)
        closed_keys.add(key)
        pending_exit_keys.discard(key)
        equity_before = current_equity(prices_today) + float(lot["shares"]) * price
        gross_proceeds = float(lot["shares"]) * price
        trade_cost = abs(gross_proceeds) * cost_model.proportional_cost + cost_model.commission_per_order
        cash += gross_proceeds - trade_cost
        total_costs += trade_cost
        total_turnover += abs(gross_proceeds) / max(1.0, equity_before)
        net_pnl = gross_proceeds - float(lot["buyNotional"]) - float(lot["buyCosts"]) - trade_cost
        ret_pct = 100.0 * net_pnl / max(1e-9, float(lot["buyNotional"]))
        actual_exit_pos = int(plan["series"].index.get_loc(date)) if date in plan["series"].index else int(plan["exitPos"])
        first_buy_pos = int(plan["series"].index.get_loc(lot["firstBuyDate"])) if lot["firstBuyDate"] in plan["series"].index else int(plan["entryPos"])
        bench_ret = _pct(plan.get("benchmarkSeries"), first_buy_pos, actual_exit_pos) if plan.get("benchmarkSeries") is not None else None
        actual_exit_offset = int(actual_exit_pos) - int(plan["eventPos"])
        actual_entry_offset = int(first_buy_pos) - int(plan["eventPos"])
        trade_rows.append(
            {
                "symbol": plan["symbol"],
                "eventType": plan["eventType"],
                "eventName": plan["eventName"],
                "eventDate": plan["eventDate"].isoformat(),
                "windowType": "mega_release_pre_event_hype_accumulation",
                "windowLabel": f"start {_offset_label(actual_entry_offset)} / DCA dips / exit {_offset_label(actual_exit_offset)}",
                "entryDate": str(lot["firstBuyDate"].date()),
                "exitDate": str(date.date()),
                "plannedExitDate": str(plan["exitDate"].date()),
                "exitReason": reason,
                "entryPrice": round(float(lot["avgPrice"]), 6),
                "exitPrice": round(float(price), 6),
                "buyCount": int(lot["buyCount"]),
                "buyNotional": round(float(lot["buyNotional"]), 2),
                "sellNotional": round(float(gross_proceeds), 2),
                "returnPct": round(float(ret_pct), 4),
                "benchmarkReturnPct": _round(bench_ret),
                "excessReturnPct": _round(ret_pct - bench_ret if bench_ret is not None else None),
                "materialityScore": _round(plan.get("materialityScore"), 2),
            }
        )
        orders.append(
            {
                "date": str(date.date()),
                "signalDate": str((signal_date or lot["firstBuyDate"]).date()),
                "symbol": plan["symbol"],
                "price": round(float(price), 6),
                "deltaShares": round(-float(lot["shares"]), 6),
                "notional": round(-float(gross_proceeds), 2),
                "cost": round(float(trade_cost), 4),
                "targetWeight": 0.0,
                "boundary": f"mega_release_{reason}",
                "eventName": plan["eventName"],
                "avgCost": round(float(lot["avgPrice"]), 6),
                "buyCount": int(lot["buyCount"]),
            }
        )

    pending_buys_by_date: Dict[pd.Timestamp, List[Tuple[Dict[str, Any], pd.Timestamp, str]]] = {}
    pending_exits_by_date: Dict[pd.Timestamp, List[Tuple[Dict[str, Any], pd.Timestamp, str]]] = {}
    pending_exit_keys: set[str] = set()

    def next_trading_date_for_plan(plan: Dict[str, Any], signal_date: pd.Timestamp) -> Optional[pd.Timestamp]:
        series = plan["series"]
        if signal_date not in series.index:
            return None
        signal_pos = int(series.index.get_loc(signal_date))
        execution_pos = signal_pos + 1
        if execution_pos >= len(series) or execution_pos > int(plan["exitPos"]):
            return None
        execution_date = series.index[execution_pos]
        if execution_date < sim_close.index[0] or execution_date > sim_close.index[-1]:
            return None
        return execution_date

    def schedule_next_day_buy(plan: Dict[str, Any], signal_date: pd.Timestamp, reason: str) -> None:
        execution_date = next_trading_date_for_plan(plan, signal_date)
        if execution_date is None or execution_date >= plan["exitDate"]:
            return
        pending_buys_by_date.setdefault(execution_date, []).append((plan, signal_date, reason))

    def schedule_next_day_exit(plan: Dict[str, Any], signal_date: pd.Timestamp, reason: str) -> None:
        execution_date = next_trading_date_for_plan(plan, signal_date)
        if execution_date is None or plan["key"] in pending_exit_keys:
            return
        pending_exit_keys.add(plan["key"])
        pending_exits_by_date.setdefault(execution_date, []).append((plan, signal_date, reason))

    def passes_add_risk_filters(plan: Dict[str, Any], lot: Dict[str, Any], price: float, pos: int) -> bool:
        first_price = float(lot.get("firstBuyPrice") or lot.get("avgPrice") or 0.0)
        if first_price > 0 and max_drawdown_from_first_buy_pct > 0:
            if price <= first_price * (1.0 - max_drawdown_from_first_buy_pct / 100.0):
                return False
        benchmark_series = plan.get("benchmarkSeries")
        if benchmark_series is not None and max_underperformance_vs_benchmark_pct > 0:
            first_pos = int(plan["series"].index.get_loc(lot["firstBuyDate"])) if lot["firstBuyDate"] in plan["series"].index else int(plan["entryPos"])
            stock_ret = _pct(plan["series"], first_pos, pos)
            bench_ret = _pct(benchmark_series, first_pos, pos)
            if stock_ret is not None and bench_ret is not None and (stock_ret - bench_ret) <= -max_underperformance_vs_benchmark_pct:
                return False
        return True

    for date in sim_close.index:
        prices_today = sim_close.loc[date, trade_symbols].dropna()
        if prices_today.empty:
            continue

        # Dynamic risk/profit exits execute before any same-day adds.
        for pending_plan, signal_date, reason in pending_exits_by_date.pop(date, []):
            if pending_plan["key"] not in closed_keys:
                exit_for_plan(pending_plan, date, prices_today, reason, signal_date=signal_date)

        # Scheduled pre-release exit.
        for plan in planned_exits_by_date.get(date, []):
            if plan["key"] not in closed_keys:
                exit_for_plan(plan, date, prices_today, "scheduled_pre_release_exit", signal_date=plan["exitDate"])

        # Pending DCA orders execute at the next close after the signal close.
        for pending_plan, signal_date, reason in pending_buys_by_date.pop(date, []):
            if pending_plan["key"] in closed_keys:
                continue
            if date not in pending_plan["series"].index:
                continue
            execution_pos = int(pending_plan["series"].index.get_loc(date))
            if execution_pos >= int(pending_plan["exitPos"]):
                continue
            buy_for_plan(pending_plan, date, prices_today, reason, signal_date=signal_date)

        for plan in plans:
            if plan["key"] in closed_keys:
                continue
            series = plan["series"]
            if date not in series.index:
                continue
            pos = int(series.index.get_loc(date))
            if pos < int(plan["entryPos"]) or pos >= int(plan["exitPos"]):
                continue
            lot = lots.get(plan["key"])
            price = _safe_float(prices_today.get(plan["symbol"]))
            if price is None or price <= 0:
                continue
            if lot is None:
                if pos == int(plan["entryPos"]):
                    buy_for_plan(plan, date, prices_today, "initial_entry", signal_date=date)
                continue

            avg_cost = float(lot.get("avgPrice") or 0.0)
            if avg_cost > 0 and plan["key"] not in pending_exit_keys:
                unrealized_pct = (price / avg_cost - 1.0) * 100.0
                if take_profit_pct > 0 and unrealized_pct >= take_profit_pct:
                    schedule_next_day_exit(plan, date, "take_profit_pre_release")
                    continue
                if stop_loss_pct > 0 and unrealized_pct <= -stop_loss_pct:
                    schedule_next_day_exit(plan, date, "stop_loss_pre_release")
                    continue

            if pos > int(plan["stopBuyPos"]):
                continue
            if int(lot.get("buyCount") or 0) >= max_buys_per_event:
                continue
            if pos - int(lot.get("lastBuyPos", pos)) < min_days_between_buys:
                continue
            if avg_cost > 0 and price <= avg_cost * (1.0 - dip_trigger_pct / 100.0):
                if passes_add_risk_filters(plan, lot, price, pos):
                    schedule_next_day_buy(plan, date, "controlled_dip_add_next_close")

        equity = current_equity(prices_today)
        gross = current_exposure(prices_today) / max(1.0, equity)
        equity_curve.append({"date": str(date.date()), "equity": round(float(equity), 4), "cash": round(float(cash), 4), "grossExposure": round(float(gross), 6)})

    buy_counts = [int(x.get("buyCount") or 0) for x in trade_rows]
    multi_buy = sum(1 for x in buy_counts if x > 1)
    take_profit_exits = sum(1 for x in trade_rows if x.get("exitReason") == "take_profit_pre_release")
    stop_loss_exits = sum(1 for x in trade_rows if x.get("exitReason") == "stop_loss_pre_release")
    scheduled_exits = sum(1 for x in trade_rows if x.get("exitReason") == "scheduled_pre_release_exit")
    auto_note = ""
    if auto_select_exit:
        auto_note = f" Exit timing selected from {selected_exit_source}: {_offset_label(exit_offset)}."
    hypothesis = (
        f"Mega-release hype-harvest: start around {_offset_label(initial_entry_offset)}, sell before release around {_offset_label(exit_offset)}, "
        f"add {'$' + str(round(buy_amount_raw, 2)) if buy_amount_raw is not None else str(round(buy_pct * 100, 2)) + '% of equity'} "
        f"only after controlled {dip_trigger_pct:.2f}% dips below average cost, max {max_buys_per_event} buys/event, "
        f"and stop new buys around {_offset_label(stop_buy_offset)}.{auto_note} "
        f"Completed {len(trade_rows)} trade(s); {multi_buy} used dip adds; "
        f"exits: {scheduled_exits} scheduled, {take_profit_exits} take-profit, {stop_loss_exits} stop-loss."
    )
    avg_buys = _avg_or_none([float(x) for x in buy_counts]) if buy_counts else None
    diagnostics = _collect_event_diagnostics(
        plans,
        {
            **params,
            "entry_offsets": [initial_entry_offset],
            "exit_offsets": candidate_exit_offsets,
            "min_events_per_window": min_events_per_window,
        },
        request,
    )
    spike_summary = diagnostics.get("spikeSummary") or []
    extra_metrics = {
        "avgBuysPerEvent": avg_buys,
        "eventsWithDipAdds": multi_buy,
        "takeProfitExits": take_profit_exits,
        "stopLossExits": stop_loss_exits,
        "scheduledExits": scheduled_exits,
        "avgBestSpikeDaysBefore": spike_summary[0].get("avgDaysBeforeStart") if spike_summary else None,
        "selectedExitOffset": exit_offset,
        "selectedExitSource": selected_exit_source,
    }
    diagnostic_event_study = {
        "bestWindowStats": diagnostics.get("bestWindowStats", [])[:80],
        "selectionWindowStats": selection_window_stats[:80],
        "intensityWindowStats": diagnostics.get("intensityWindowStats", [])[:80],
        "eventTypeStats": diagnostics.get("eventTypeStats", [])[:120],
        "bucketStats": diagnostics.get("bucketStats", []),
        "bucketByTypeStats": diagnostics.get("bucketByTypeStats", [])[:120],
        "spikeSummary": spike_summary,
        "bestSpikeByEvent": diagnostics.get("bestSpikeByEvent", [])[:300],
        "paramsUsed": diagnostics.get("paramsUsed", params),
        "accumulationTrades": trade_rows[:500],
    }
    result = _build_event_result(
        run_id=run_id,
        request=request,
        strategy=strategy,
        params=params,
        close=close,
        audit=audit,
        equity_curve=equity_curve,
        orders=orders,
        trade_rows=trade_rows,
        event_rows=event_rows,
        skipped_events=skipped_events,
        hypothesis=hypothesis,
        window_type="mega_release_pre_event_hype_accumulation",
        window_label=f"start {_offset_label(initial_entry_offset)} / DCA dips / exit {_offset_label(exit_offset)}",
        total_costs=total_costs,
        total_turnover=total_turnover,
        extra_metrics=extra_metrics,
        extra_event_study=diagnostic_event_study,
    )
    if auto_select_exit and selected_exit_source == "full_sample_in_sample":
        result.setdefault("warnings", []).append("auto_select_exit_offset used the full sample because no train split was supplied. Treat the selected exit as in-sample research, not validation.")
    result.setdefault("warnings", []).append("This strategy now exits before release by default to harvest pre-event hype and avoid launch/review binary risk.")
    result.setdefault("warnings", []).append("Dip adds are blocked when the position has broken too far below first buy or underperformed the benchmark beyond the configured threshold.")
    return result
