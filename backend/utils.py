from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, Optional

try:
    import numpy as np
    import pandas as pd
except Exception:  # pragma: no cover
    np = None  # type: ignore
    pd = None  # type: ignore

DEFAULT_OUTPUT_DIR = "data/backtester/latest"
DEFAULT_DB_PATH = "data/backtester/research_backtester.sqlite"


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def to_float(value: Any) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        out = float(value)
        if math.isnan(out) or math.isinf(out):
            return None
        return out
    except Exception:
        return None


def parse_date(value: Any) -> Optional[dt.date]:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    text = str(value).strip()[:10]
    if not text:
        return None
    try:
        return dt.date.fromisoformat(text)
    except Exception:
        return None


def safe_filename(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_") or "unknown"


def make_json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if np is not None:
        if isinstance(value, np.bool_):
            return bool(value)
        if isinstance(value, np.integer):
            return int(value)
        if isinstance(value, np.floating):
            x = float(value)
            return x if math.isfinite(x) else None
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if pd is not None and isinstance(value, pd.Timestamp):
        return None if pd.isna(value) else value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): make_json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [make_json_safe(v) for v in value]
    try:
        if pd is not None and pd.isna(value):
            return None
    except Exception:
        pass
    return value


def json_dumps_safe(value: Any, **kwargs: Any) -> str:
    kwargs.setdefault("allow_nan", False)
    kwargs.setdefault("default", str)
    return json.dumps(make_json_safe(value), **kwargs)


def json_dumps_stable(value: Any) -> str:
    return json.dumps(make_json_safe(value), sort_keys=True, separators=(",", ":"), default=str, allow_nan=False)


def params_cache_key(path: str, params: Optional[Dict[str, Any]]) -> str:
    clean_params = {k: v for k, v in (params or {}).items() if k.lower() != "apikey" and v is not None}
    raw = json_dumps_stable({"path": path.lstrip("/"), "params": clean_params})
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
