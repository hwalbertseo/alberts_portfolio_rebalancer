from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable, Optional

CONFIG_PATH = Path(
    os.getenv("BACKTEST_CONFIG_PATH", Path(__file__).with_name("config.json"))
)


def _load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {}

    try:
        with CONFIG_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        print(f"warning: failed to load backtester config {CONFIG_PATH}: {exc}")
        return {}


CONFIG = _load_config()


def _get_path(path: str, default: Any = None) -> Any:
    cur: Any = CONFIG

    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]

    return cur


def _env_or_config(
    env_names: str | Iterable[str],
    config_path: str,
    default: Any = None,
) -> Any:
    names = [env_names] if isinstance(env_names, str) else list(env_names)

    for name in names:
        value = os.getenv(name)
        if value not in (None, ""):
            return value

    value = _get_path(config_path, default)
    return default if value in (None, "") else value


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except Exception:
        return float(default)


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return int(default)


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value

    if value is None:
        return default

    return str(value).strip().lower() in {"1", "true", "yes", "on"}


# =============================================================================
# Existing connector config readers
# =============================================================================
# FMP + Tradier credentials already live in:
#
#   backend/fmp_connector/fmp_code.json
#   backend/tradier_connector/tradier_code.json
#
# So this file intentionally does NOT read fmp/tradier secrets from
# backtester/config.json. Environment variables may still override them.


def _load_fmp_from_existing_connector() -> dict[str, Any]:
    try:
        from fmp_connector.connector import FMPConnector

        connector = FMPConnector()
        return {
            "api_key": getattr(connector, "TOKEN", None),
            "base_url": getattr(
                connector,
                "BASE",
                "https://financialmodelingprep.com/stable",
            ),
        }
    except Exception as exc:
        print(f"warning: failed to load FMP connector config: {exc}")
        return {
            "api_key": None,
            "base_url": "https://financialmodelingprep.com/stable",
        }


def _load_tradier_from_existing_connector(sandbox: bool = False) -> dict[str, Any]:
    try:
        from tradier_connector.connector import TradierConnector

        connector = TradierConnector(sandbox=sandbox)
        return {
            "name": getattr(connector, "name", None),
            "token": getattr(connector, "TOKEN", None),
            "account_id": getattr(connector, "ACCOUNT_ID", None),
            "base_url": getattr(connector, "BASE", None),
            "sandbox": sandbox,
        }
    except Exception as exc:
        print(f"warning: failed to load Tradier connector config: {exc}")
        return {
            "name": None,
            "token": None,
            "account_id": None,
            "base_url": None,
            "sandbox": sandbox,
        }


_FMP_CONNECTOR_CONFIG = _load_fmp_from_existing_connector()

# You can still override sandbox mode with env, but not through backtester/config.json.
TRADIER_SANDBOX = _as_bool(os.getenv("TRADIER_SANDBOX"), False)
_TRADIER_CONNECTOR_CONFIG = _load_tradier_from_existing_connector(
    sandbox=TRADIER_SANDBOX
)


# =============================================================================
# Paths
# =============================================================================

BACKTEST_DB_PATH = Path(
    _env_or_config(
        "BACKTEST_DB_PATH",
        "paths.backtest_db_path",
        "data/backtester/research_backtester.sqlite",
    )
)


# =============================================================================
# FMP
# =============================================================================
# Kept for compatibility with backtester/providers.py, but sourced from the
# existing FMP connector instead of config.json.

FMP_BASE_URL = str(
    os.getenv("FMP_BASE_URL")
    or _FMP_CONNECTOR_CONFIG.get("base_url")
    or "https://financialmodelingprep.com/stable"
).rstrip("/")

FMP_API_KEY_ENV_NAMES = (
    "FMP_API_KEY",
    "FMP_TOKEN",
    "FINANCIAL_MODELING_PREP_API_KEY",
)

FMP_API_KEY = (
    os.getenv("FMP_API_KEY")
    or os.getenv("FMP_TOKEN")
    or os.getenv("FINANCIAL_MODELING_PREP_API_KEY")
    or _FMP_CONNECTOR_CONFIG.get("api_key")
)


# =============================================================================
# Tradier
# =============================================================================
# Kept for portfolio route compatibility, but sourced from the existing Tradier
# connector instead of config.json.

TRADIER_NAME = (
    os.getenv("TRADIER_NAME")
    or _TRADIER_CONNECTOR_CONFIG.get("name")
    or "Backtester User"
)

TRADIER_TOKEN = (
    os.getenv("TRADIER_TOKEN")
    or _TRADIER_CONNECTOR_CONFIG.get("token")
)

TRADIER_ACCOUNT_ID = (
    os.getenv("TRADIER_ACCOUNT_ID")
    or _TRADIER_CONNECTOR_CONFIG.get("account_id")
)

TRADIER_BASE_URL = (
    os.getenv("TRADIER_BASE_URL")
    or _TRADIER_CONNECTOR_CONFIG.get("base_url")
)

# Legacy names kept so other files do not break if they import them.
TRADIER_SANDBOX_TOKEN = TRADIER_TOKEN
TRADIER_SANDBOX_ACCOUNT_ID = TRADIER_ACCOUNT_ID


# =============================================================================
# OpenAI reviewer
# =============================================================================

OPENAI_API_KEY = _env_or_config("OPENAI_API_KEY", "openai.api_key", None)
OPENAI_MODEL = str(_env_or_config("OPENAI_MODEL", "openai.model", "gpt-5-nano"))
OPENAI_TIMEOUT_SECONDS = _as_int(
    _env_or_config("OPENAI_TIMEOUT_SECONDS", "openai.timeout_seconds", 45),
    45,
)
OPENAI_MAX_OUTPUT_TOKENS = _as_int(
    _env_or_config("OPENAI_MAX_OUTPUT_TOKENS", "openai.max_output_tokens", 1200),
    1200,
)


# =============================================================================
# Backtest defaults
# =============================================================================

DEFAULT_INITIAL_CAPITAL = _as_float(
    _env_or_config("BACKTEST_INITIAL_CAPITAL", "backtest.initial_capital", 100000),
    100000,
)

DEFAULT_BENCHMARK = str(
    _env_or_config("BACKTEST_BENCHMARK", "backtest.benchmark", "SPY")
)

DEFAULT_DATA_SOURCE = str(
    _env_or_config("BACKTEST_DATA_SOURCE", "backtest.data_source", "fmp")
)

DEFAULT_COMMISSION_PER_ORDER = _as_float(
    _env_or_config(
        "BACKTEST_COMMISSION_PER_ORDER",
        "backtest.commission_per_order",
        0.0,
    ),
    0.0,
)

DEFAULT_SLIPPAGE_BPS = _as_float(
    _env_or_config("BACKTEST_SLIPPAGE_BPS", "backtest.slippage_bps", 2.0),
    2.0,
)

DEFAULT_SPREAD_BPS = _as_float(
    _env_or_config("BACKTEST_SPREAD_BPS", "backtest.spread_bps", 1.0),
    1.0,
)

DEFAULT_REBALANCE_FREQUENCY = str(
    _env_or_config(
        "BACKTEST_REBALANCE_FREQUENCY",
        "backtest.rebalance_frequency",
        "monthly",
    )
)

DEFAULT_MAX_GROSS_EXPOSURE = _as_float(
    _env_or_config(
        "BACKTEST_MAX_GROSS_EXPOSURE",
        "backtest.max_gross_exposure",
        1.0,
    ),
    1.0,
)

DEFAULT_MIN_PRICE = _as_float(
    _env_or_config("BACKTEST_MIN_PRICE", "backtest.min_price", 1.0),
    1.0,
)

DEFAULT_WARMUP_DAYS = _as_int(
    _env_or_config("BACKTEST_WARMUP_DAYS", "backtest.warmup_days", 260),
    260,
)

CACHE_MAX_AGE_PRICE_DAYS = _as_int(
    _env_or_config(
        "BACKTEST_PRICE_CACHE_MAX_AGE_DAYS",
        "backtest.price_cache_max_age_days",
        30,
    ),
    30,
)


def public_config() -> dict[str, Any]:
    """Return non-secret config for diagnostics/UI."""

    return {
        "configPath": str(CONFIG_PATH),
        "dbPath": str(BACKTEST_DB_PATH),
        "fmpBaseUrl": FMP_BASE_URL,
        "hasFmpApiKey": bool(FMP_API_KEY),
        "hasOpenAiApiKey": bool(OPENAI_API_KEY),
        "openAiModel": OPENAI_MODEL,
        "tradierSandbox": TRADIER_SANDBOX,
        "tradierBaseUrl": TRADIER_BASE_URL,
        "hasTradierToken": bool(TRADIER_TOKEN),
        "hasTradierAccountId": bool(TRADIER_ACCOUNT_ID),
        "defaults": {
            "initialCapital": DEFAULT_INITIAL_CAPITAL,
            "benchmark": DEFAULT_BENCHMARK,
            "dataSource": DEFAULT_DATA_SOURCE,
            "commissionPerOrder": DEFAULT_COMMISSION_PER_ORDER,
            "slippageBps": DEFAULT_SLIPPAGE_BPS,
            "spreadBps": DEFAULT_SPREAD_BPS,
            "rebalanceFrequency": DEFAULT_REBALANCE_FREQUENCY,
            "maxGrossExposure": DEFAULT_MAX_GROSS_EXPOSURE,
            "minPrice": DEFAULT_MIN_PRICE,
            "warmupDays": DEFAULT_WARMUP_DAYS,
            "priceCacheMaxAgeDays": CACHE_MAX_AGE_PRICE_DAYS,
        },
    }