from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any, Optional

try:
    from backtester.config import CONFIG
except Exception:  # pragma: no cover
    CONFIG = {}


def _get_path(path: str, default: Any = None) -> Any:
    cur: Any = CONFIG
    for part in path.split('.'):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def _env_or_config(env_name: str, config_path: str, default: Any = None) -> Any:
    value = os.getenv(env_name)
    if value not in (None, ''):
        return value
    value = _get_path(config_path, default)
    return default if value in (None, '') else value


def _as_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {'1', 'true', 'yes', 'on'}


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return int(default)


AUTH_ENABLED = _as_bool(_env_or_config('STONKS_AUTH_ENABLED', 'auth.enabled', True), True)
AUTH_USERNAME = str(_env_or_config('STONKS_AUTH_USERNAME', 'auth.username', 'admin'))
AUTH_PASSWORD = str(_env_or_config('STONKS_AUTH_PASSWORD', 'auth.password', 'change-me-now'))
AUTH_PASSWORD_SHA256 = _env_or_config('STONKS_AUTH_PASSWORD_SHA256', 'auth.password_sha256', None)
AUTH_TOKEN_SECRET = str(_env_or_config('STONKS_AUTH_TOKEN_SECRET', 'auth.token_secret', 'change-this-token-secret-now'))
AUTH_TOKEN_TTL_HOURS = _as_int(_env_or_config('STONKS_AUTH_TOKEN_TTL_HOURS', 'auth.token_ttl_hours', 24), 24)


def auth_enabled() -> bool:
    return bool(AUTH_ENABLED)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _b64url_decode(text: str) -> bytes:
    padded = text + '=' * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode(padded.encode('ascii'))


def _sign(payload_b64: str) -> str:
    digest = hmac.new(AUTH_TOKEN_SECRET.encode('utf-8'), payload_b64.encode('utf-8'), hashlib.sha256).digest()
    return _b64url_encode(digest)


def _hash_password(password: str) -> str:
    return hashlib.sha256(password.encode('utf-8')).hexdigest()


def verify_password(username: str, password: str) -> bool:
    if username != AUTH_USERNAME:
        return False

    if AUTH_PASSWORD_SHA256:
        expected = str(AUTH_PASSWORD_SHA256).strip().lower()
        actual = _hash_password(password).lower()
        return hmac.compare_digest(actual, expected)

    return hmac.compare_digest(password, AUTH_PASSWORD)


def create_access_token(username: str) -> str:
    now = int(time.time())
    payload = {
        'sub': username,
        'iat': now,
        'exp': now + max(1, AUTH_TOKEN_TTL_HOURS) * 3600,
        'typ': 'stonks_access_token',
    }
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(',', ':'), sort_keys=True).encode('utf-8'))
    return f'{payload_b64}.{_sign(payload_b64)}'


def verify_access_token(token: Optional[str]) -> Optional[dict[str, Any]]:
    if not token or '.' not in token:
        return None

    try:
        payload_b64, signature = token.split('.', 1)
    except ValueError:
        return None

    expected = _sign(payload_b64)
    if not hmac.compare_digest(signature, expected):
        return None

    try:
        payload = json.loads(_b64url_decode(payload_b64).decode('utf-8'))
    except Exception:
        return None

    if payload.get('typ') != 'stonks_access_token':
        return None

    try:
        exp = int(payload.get('exp') or 0)
    except Exception:
        return None

    if exp < int(time.time()):
        return None

    if payload.get('sub') != AUTH_USERNAME:
        return None

    return payload


def extract_bearer_token(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2:
        return None
    scheme, token = parts
    if scheme.lower() != 'bearer':
        return None
    return token.strip() or None


def public_auth_config() -> dict[str, Any]:
    return {
        'enabled': AUTH_ENABLED,
        'username': AUTH_USERNAME,
        'tokenTtlHours': AUTH_TOKEN_TTL_HOURS,
        'usingPasswordHash': bool(AUTH_PASSWORD_SHA256),
        'usingDefaultPassword': AUTH_PASSWORD == 'change-me-now' and not AUTH_PASSWORD_SHA256,
        'usingDefaultTokenSecret': AUTH_TOKEN_SECRET == 'change-this-token-secret-now',
    }
