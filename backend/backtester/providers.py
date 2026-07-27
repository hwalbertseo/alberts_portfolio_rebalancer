from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import time
from typing import Any, Dict, List, Optional

import requests

from .config import CACHE_MAX_AGE_PRICE_DAYS, FMP_API_KEY, FMP_API_KEY_ENV_NAMES, FMP_BASE_URL
from .storage import ResearchBacktestDB, utc_now_iso


def _parse_float(value: Any) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        out = float(value)
        if not math.isfinite(out):
            return None
        return out
    except Exception:
        return None


def _cache_key(path: str, params: Dict[str, Any]) -> str:
    clean = {k: v for k, v in params.items() if k.lower() != "apikey" and v is not None}
    raw = json.dumps({"path": path.strip("/"), "params": clean}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class FMPProvider:
    """Thin FMP client with SQLite caching and price normalization.

    The provider only fetches data.  It does not define entries, exits, scores,
    or measurements.  This separation is deliberate.
    """

    source_name = "fmp"

    def __init__(self, db: ResearchBacktestDB, calls_per_minute: int = 120) -> None:
        self.db = db
        self.calls_per_minute = max(1, min(300, int(calls_per_minute or 120)))
        self.last_call_at: Optional[float] = None
        self.api_calls = 0
        self.cache_hits = 0

    @staticmethod
    def api_key() -> Optional[str]:
        for name in FMP_API_KEY_ENV_NAMES:
            value = os.getenv(name)
            if value:
                return value
        # FMP_API_KEY may come from the existing fmp_connector/fmp_code.json file.
        # The old provider only checked environment variables, so public_config()
        # could say an API key existed while live runs still failed with
        # "Missing FMP API key."
        return FMP_API_KEY

    def _sleep_for_rate_limit(self) -> None:
        min_gap = 60.0 / self.calls_per_minute
        now = time.monotonic()
        if self.last_call_at is not None and now - self.last_call_at < min_gap:
            time.sleep(min_gap - (now - self.last_call_at))
        self.last_call_at = time.monotonic()

    def get(self, path: str, params: Optional[Dict[str, Any]] = None, max_age_days: Optional[int] = 30) -> Any:
        api_key = self.api_key()
        if not api_key:
            raise RuntimeError("Missing FMP API key. Set FMP_API_KEY or FMP_TOKEN in the backend environment.")
        clean_path = path.strip("/")
        request_params = {k: v for k, v in (params or {}).items() if v is not None}
        key = _cache_key(clean_path, request_params)
        cached = self.db.get_api_cache(key)
        if cached and max_age_days is not None:
            fetched_at = dt.datetime.fromisoformat(cached["fetched_at"])
            if fetched_at.tzinfo is None:
                fetched_at = fetched_at.replace(tzinfo=dt.timezone.utc)
            age = dt.datetime.now(dt.timezone.utc) - fetched_at.astimezone(dt.timezone.utc)
            if age <= dt.timedelta(days=max_age_days):
                self.cache_hits += 1
                return cached["payload"]

        self._sleep_for_rate_limit()
        url = f"{FMP_BASE_URL}/{clean_path}"
        response = requests.get(url, params={**request_params, "apikey": api_key}, timeout=30)
        if response.status_code >= 400:
            raise RuntimeError(f"FMP HTTP {response.status_code} for {clean_path}: {response.text[:300]}")
        payload = response.json()
        self.api_calls += 1
        self.db.set_api_cache(key, clean_path, request_params, payload)
        return payload

    def fetch_daily_prices(self, symbol: str, start: str, end: str) -> List[Dict[str, Any]]:
        payload = self.get(
            "historical-price-eod/full",
            {"symbol": symbol.upper().strip(), "from": start, "to": end},
            max_age_days=CACHE_MAX_AGE_PRICE_DAYS,
        )
        if isinstance(payload, dict):
            raw_rows = payload.get("historical") or payload.get("data") or []
        elif isinstance(payload, list):
            raw_rows = payload
        else:
            raw_rows = []

        rows: List[Dict[str, Any]] = []
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            date = str(row.get("date") or "")[:10]
            adj_close = _parse_float(row.get("adjClose") or row.get("adjClosePrice") or row.get("close"))
            close = _parse_float(row.get("close")) or adj_close
            if not date or adj_close is None or adj_close <= 0:
                continue
            rows.append(
                {
                    "symbol": symbol.upper().strip(),
                    "date": date,
                    "open": _parse_float(row.get("open")),
                    "high": _parse_float(row.get("high")),
                    "low": _parse_float(row.get("low")),
                    "close": close,
                    "adj_close": adj_close,
                    "volume": _parse_float(row.get("volume")),
                    "fetched_at": utc_now_iso(),
                }
            )
        rows.sort(key=lambda r: r["date"])
        self.db.insert_prices(rows, self.source_name)
        return rows
