import os
import json
import requests
from typing import Any, Dict, Optional


class FMPConnector:
    def __init__(self, token: Optional[str] = None):
        dir_path = os.path.dirname(os.path.realpath(__file__))
        secrets_path = os.path.join(dir_path, "fmp_code.json")
        file_secrets: Dict[str, Any] = {}
        if os.path.exists(secrets_path):
            with open(secrets_path) as f:
                file_secrets = json.load(f)

        self.TOKEN = token or os.getenv("FMP_API_KEY") or file_secrets.get("token")
        if not self.TOKEN:
            raise RuntimeError("Missing FMP API key. Set FMP_API_KEY or provide local fmp_code.json fallback.")
        self.BASE = os.getenv("FMP_BASE_URL", "https://financialmodelingprep.com/stable")

    def _get(self, path: str, **params) -> Any:
        url = f"{self.BASE}/{path}"
        params["apikey"] = self.TOKEN

        resp = requests.get(url, params=params, timeout=20)
        resp.raise_for_status()
        return resp.json()

    @staticmethod
    def _first_item(payload: Any) -> Dict[str, Any]:
        if isinstance(payload, list):
            return payload[0] if payload else {}
        if isinstance(payload, dict):
            return payload
        return {}

    @staticmethod
    def _to_float(value: Any) -> Optional[float]:
        try:
            if value is None or value == "":
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _first_number(*values: Any) -> Optional[float]:
        for v in values:
            out = FMPConnector._to_float(v)
            if out is not None:
                return out
        return None

    @staticmethod
    def _safe_div(a: Any, b: Any) -> Optional[float]:
        a_num = FMPConnector._to_float(a)
        b_num = FMPConnector._to_float(b)
        if a_num is None or b_num in (None, 0):
            return None
        return a_num / b_num

    def get_profile(self, symbol: str) -> Dict[str, Any]:
        payload = self._get("profile", symbol=symbol.upper())
        return self._first_item(payload)

    def get_key_metrics_ttm(self, symbol: str) -> Dict[str, Any]:
        payload = self._get("key-metrics-ttm", symbol=symbol.upper())
        return self._first_item(payload)

    def get_ratios_ttm(self, symbol: str) -> Dict[str, Any]:
        payload = self._get("ratios-ttm", symbol=symbol.upper())
        return self._first_item(payload)

    def get_key_metrics(self, symbol: str) -> Dict[str, Any]:
        payload = self._get("key-metrics", symbol=symbol.upper())
        return self._first_item(payload)

    def get_ratios(self, symbol: str) -> Dict[str, Any]:
        payload = self._get("ratios", symbol=symbol.upper())
        return self._first_item(payload)

    def get_fundamentals_summary(self, symbol: str) -> Dict[str, Any]:
        symbol = symbol.upper()

        profile = self.get_profile(symbol)

        key_metrics = self.get_key_metrics_ttm(symbol)
        ratios = self.get_ratios_ttm(symbol)

        if not key_metrics:
            key_metrics = self.get_key_metrics(symbol)
        if not ratios:
            ratios = self.get_ratios(symbol)

        pe = self._first_number(
            ratios.get("priceToEarningsRatioTTM"),
            ratios.get("priceToEarningsRatio"),
            key_metrics.get("peRatioTTM"),
            key_metrics.get("peRatio"),
            profile.get("pe"),
        )

        eps = self._first_number(
            profile.get("eps"),
            ratios.get("netIncomePerShareTTM"),
            key_metrics.get("netIncomePerShareTTM"),
            self._safe_div(profile.get("price"), pe),
        )

        roe = self._first_number(
            ratios.get("returnOnEquityTTM"),
            ratios.get("returnOnEquity"),
            self._safe_div(
                ratios.get("netIncomePerShareTTM"),
                ratios.get("shareholdersEquityPerShareTTM"),
            ),
        )

        roa = self._first_number(
            ratios.get("returnOnAssetsTTM"),
            ratios.get("returnOnAssets"),
            (
                self._to_float(ratios.get("netProfitMarginTTM")) *
                self._to_float(ratios.get("assetTurnoverTTM"))
                if self._to_float(ratios.get("netProfitMarginTTM")) is not None
                and self._to_float(ratios.get("assetTurnoverTTM")) is not None
                else None
            ),
        )

        market_cap = self._first_number(
            profile.get("mktCap"),
            profile.get("marketCap"),
        )

        price = self._first_number(profile.get("price"))

        return {
            "symbol": symbol,
            "companyName": profile.get("companyName"),
            "sector": profile.get("sector"),
            "industry": profile.get("industry"),
            "exchange": profile.get("exchangeShortName") or profile.get("exchange"),
            "marketCap": market_cap,
            "price": price,
            "pe": pe,
            "eps": eps,
            "roe": roe,
            "roa": roa,
            "source": {
                "profile": bool(profile),
                "key_metrics": bool(key_metrics),
                "ratios": bool(ratios),
            },
            "raw": {
                "profile": profile,
                "key_metrics": key_metrics,
                "ratios": ratios,
            },
        }