import os
import requests
import datetime, pytz
import json

EASTERN = pytz.timezone("US/Eastern")
MARKET_CLOSE_HOUR = 16  # 4:00pm ET

class TradierConnector:
    def __init__(self, token=None, sandbox=False):
        """Tradier API wrapper.

        Secrets are read from environment variables first so production/cloud
        deployments do not need a token JSON file on disk. tradier_code.json is
        still supported as a local-development fallback only.
        """
        dir_path = os.path.dirname(os.path.realpath(__file__))
        secrets_path = os.path.join(dir_path, "tradier_code.json")
        file_secrets = {}
        if os.path.exists(secrets_path):
            with open(secrets_path) as f:
                file_secrets = json.load(f)

        self.name = os.getenv("TRADIER_NAME") or file_secrets.get("name", "tradier")
        if sandbox:
            self.TOKEN = token or os.getenv("TRADIER_SANDBOX_TOKEN") or file_secrets.get("sandbox_token")
            self.ACCOUNT_ID = os.getenv("TRADIER_SANDBOX_ACCOUNT_ID") or file_secrets.get("sandbox_account_id")
            self.BASE = os.getenv("TRADIER_SANDBOX_BASE_URL", "https://sandbox.tradier.com/v1")
        else:
            self.TOKEN = token or os.getenv("TRADIER_TOKEN") or file_secrets.get("token")
            self.ACCOUNT_ID = os.getenv("TRADIER_ACCOUNT_ID") or file_secrets.get("account_id")
            self.BASE = os.getenv("TRADIER_BASE_URL", "https://api.tradier.com/v1")

        if not self.TOKEN or not self.ACCOUNT_ID:
            mode = "sandbox" if sandbox else "live"
            raise RuntimeError(
                f"Missing Tradier {mode} credentials. Set TRADIER_TOKEN/TRADIER_ACCOUNT_ID "
                "or TRADIER_SANDBOX_TOKEN/TRADIER_SANDBOX_ACCOUNT_ID, or provide a local tradier_code.json fallback."
            )

        self.headers = {
            "Authorization": f"Bearer {self.TOKEN}",
            "Accept": "application/json",
        }

    @staticmethod
    def _response_text(response) -> str:
        text = (response.text or "").strip()
        if not text:
            return ""
        try:
            return json.dumps(response.json(), sort_keys=True)
        except Exception:
            return text[:1000]

    def _raise_for_status_with_body(self, response, request_data: dict | None = None):
        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            body = self._response_text(response)
            parts = [f"{response.status_code} {response.reason or ''}".strip()]
            if body:
                parts.append(f"body={body}")
            if request_data:
                safe = {k: v for k, v in request_data.items() if k.lower() not in {"authorization", "token"}}
                parts.append(f"request={safe}")
            raise requests.HTTPError("; ".join(parts), response=response) from exc

    def _get(self, path: str, params: dict | None = None):
        r = requests.get(
            f"{self.BASE}{path}",
            params=params,
            headers=self.headers,
            timeout=30,
        )
        self._raise_for_status_with_body(r)
        return r.json()


    def _post(self, path: str, data: dict | None = None):
        headers = dict(self.headers)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        payload = data or {}
        r = requests.post(
            f"{self.BASE}{path}",
            data=payload,
            headers=headers,
            timeout=30,
        )
        self._raise_for_status_with_body(r, request_data=payload)
        return r.json()

    @staticmethod
    def _fmt_amount(value: float, decimals: int = 6) -> str:
        # Tradier expects form-encoded strings.  Keep enough precision for share
        # quantities, but avoid gratuitous trailing zeros in the request/debug log.
        text = f"{float(value):.{decimals}f}"
        text = text.rstrip("0").rstrip(".")
        return text or "0"

    @staticmethod
    def _sanitize_order_tag(tag: str | None, max_len: int = 80) -> str | None:
        """Return a broker-safe tag or None.

        Tradier rejects tags containing ':' and may reject other punctuation.
        The bot keeps full workflow metadata locally, so the broker-facing tag
        is intentionally conservative and must never be allowed to block an
        otherwise valid order.
        """
        cleaned = "".join(ch for ch in str(tag or "") if ch.isascii() and ch.isalnum())
        cleaned = cleaned[:max_len]
        return cleaned or None

    @staticmethod
    def _is_tag_parameter_error(exc: Exception) -> bool:
        text = str(exc).lower()
        return "tag" in text and ("invalid parameter" in text or "invalid" in text)

    def build_equity_order_payload(
        self,
        symbol: str,
        side: str,
        quantity: float | None = None,
        order_type: str = "market",
        duration: str = "day",
        price: float | None = None,
        tag: str | None = None,
        dollar_amount: float | None = None,
        dollar_field: str | None = None,
        preview: bool = False,
    ) -> dict:
        payload = {
            "class": "equity",
            "symbol": symbol.upper(),
            "side": side.lower(),
            "type": order_type.lower(),
            "duration": duration.lower(),
        }

        if dollar_amount is not None:
            field = str(dollar_field or "amount").strip()
            if not field:
                raise ValueError("dollar_field is required for dollar-based orders")
            payload[field] = self._fmt_amount(float(dollar_amount), decimals=2)
        elif quantity is not None:
            payload["quantity"] = self._fmt_amount(float(quantity), decimals=6)
        else:
            raise ValueError("Either quantity or dollar_amount must be supplied")

        if price is not None and order_type.lower() == "limit":
            payload["price"] = str(price)

        safe_tag = self._sanitize_order_tag(tag)
        if safe_tag:
            payload["tag"] = safe_tag

        if preview:
            payload["preview"] = "true"

        return payload

    def place_equity_order(
        self,
        symbol: str,
        side: str,
        quantity: float | None = None,
        order_type: str = "market",
        duration: str = "day",
        price: float | None = None,
        account_id=None,
        tag: str | None = None,
        dollar_amount: float | None = None,
        dollar_field: str | None = None,
        preview: bool = False,
    ):
        account_id = account_id or self.ACCOUNT_ID
        payload = self.build_equity_order_payload(
            symbol=symbol,
            side=side,
            quantity=quantity,
            order_type=order_type,
            duration=duration,
            price=price,
            tag=tag,
            dollar_amount=dollar_amount,
            dollar_field=dollar_field,
            preview=preview,
        )
        try:
            response = self._post(f"/accounts/{account_id}/orders", data=payload)
            if isinstance(response, dict):
                response.setdefault("_bot_request_meta", {})["broker_tag_sent"] = bool(payload.get("tag"))
            return response
        except requests.HTTPError as exc:
            # If the only visible broker complaint is the optional tag, retry the
            # exact same order payload without tag.  A broker-side tag is useful
            # for orphan recovery, but it must never prevent an order from being
            # submitted.  The local DB still stores workflow_tag and order_id.
            if payload.get("tag") and self._is_tag_parameter_error(exc):
                tagless_payload = dict(payload)
                removed_tag = tagless_payload.pop("tag", None)
                response = self._post(f"/accounts/{account_id}/orders", data=tagless_payload)
                if isinstance(response, dict):
                    response.setdefault("_bot_request_meta", {})["broker_tag_sent"] = False
                    response["_bot_request_meta"]["broker_tag_omitted_after_rejection"] = True
                    response["_bot_request_meta"]["omitted_tag"] = removed_tag
                return response
            raise

    def get_profile(self):
        return self._get("/user/profile")

    def get_balances(self, account_id=None):
        account_id = account_id or self.ACCOUNT_ID
        return self._get(f"/accounts/{account_id}/balances")

    def get_positions(self, account_id=None):
        account_id = account_id or self.ACCOUNT_ID
        return self._get(f"/accounts/{account_id}/positions")

    def get_quotes(self, symbols):
        if isinstance(symbols, str):
            symbol_list = symbols
        else:
            symbol_list = ",".join(symbols)

        return self._get(
            "/markets/quotes",
            params={"symbols": symbol_list},
        )

    def default_end_date_et(self, now=None) -> str:
        now = now or datetime.datetime.now(EASTERN)

        d = now.date() if now.hour >= MARKET_CLOSE_HOUR else (now.date() - datetime.timedelta(days=1))

        while d.weekday() >= 5:  # Sat/Sun
            d -= datetime.timedelta(days=1)

        return d.strftime("%Y-%m-%d")

    def get_historical_quotes(self, symbol: str, start: str, end: str, interval="daily"):
        return self._get(
            "/markets/history",
            params={
                "symbol": symbol,
                "interval": interval,
                "start": start,
                "end": end,
            },
        )

    def get_timesales(
        self,
        symbol: str,
        start: str,
        end: str,
        interval="5min",
        session_filter="open",
    ):
        return self._get(
            "/markets/timesales",
            params={
                "symbol": symbol,
                "interval": interval,
                "start": start,
                "end": end,
                "session_filter": session_filter,
            },
        )

    def get_option_expirations(self, symbol: str):
        return self._get(
            "/markets/options/expirations",
            params={"symbol": symbol},
        )

    def get_option_chain(self, symbol: str, expiration: str, greeks=True):
        return self._get(
            "/markets/options/chains",
            params={
                "symbol": symbol,
                "expiration": expiration,
                "greeks": str(greeks).lower(),
            },
        )

    def _delete(self, path: str, params: dict | None = None):
        r = requests.delete(
            f"{self.BASE}{path}",
            params=params,
            headers=self.headers,
            timeout=30,
        )
        self._raise_for_status_with_body(r)
        return r.json() if r.text.strip() else {"ok": True}


    def get_account_orders(self, account_id=None, include_tags: bool = False, limit: int | None = None):
        account_id = account_id or self.ACCOUNT_ID
        params = {}
        if include_tags:
            params["includeTags"] = "true"
        # Tradier may ignore unsupported query params, but keep this conservative.
        if limit is not None:
            params["limit"] = str(limit)
        return self._get(f"/accounts/{account_id}/orders", params=params)


    def get_order(self, order_id, account_id=None, include_tags: bool = False):
        account_id = account_id or self.ACCOUNT_ID
        params = {}
        if include_tags:
            params["includeTags"] = "true"
        return self._get(f"/accounts/{account_id}/orders/{order_id}", params=params)


    def cancel_order(self, order_id, account_id=None):
        account_id = account_id or self.ACCOUNT_ID
        return self._delete(f"/accounts/{account_id}/orders/{order_id}")


    def get_market_calendar(self, month: int | None = None, year: int | None = None):
        params = {}
        if month is not None:
            params["month"] = str(int(month))
        if year is not None:
            params["year"] = str(int(year))
        return self._get("/markets/calendar", params=params)