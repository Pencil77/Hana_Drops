"""Telegram Mini App initData HMAC-SHA256 verification."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any
from urllib.parse import parse_qsl


class InitDataError(ValueError):
    """Raised when Telegram WebApp initData fails validation."""


def verify_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age_sec: int = 86400,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Validate Telegram initData and return parsed user dict."""
    if not init_data or not bot_token:
        raise InitDataError("Missing initData or bot token")

    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received_hash = pairs.pop("hash", "")
    if not received_hash:
        raise InitDataError("Missing hash in initData")

    data_check_string = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected_hash, received_hash):
        raise InitDataError("Invalid initData signature")

    auth_date_raw = pairs.get("auth_date", "")
    try:
        auth_date = int(auth_date_raw)
    except ValueError as exc:
        raise InitDataError("Invalid auth_date in initData") from exc

    now = int(time.time()) if now_ts is None else now_ts
    if max_age_sec > 0 and (now - auth_date) > max_age_sec:
        raise InitDataError("Expired initData")
    if auth_date > now + 300:
        raise InitDataError("Future auth_date in initData")

    user_raw = pairs.get("user", "")
    if not user_raw:
        raise InitDataError("Missing user in initData")
    try:
        user = json.loads(user_raw)
    except json.JSONDecodeError as exc:
        raise InitDataError("Malformed user JSON in initData") from exc

    if not isinstance(user, dict) or not isinstance(user.get("id"), int):
        raise InitDataError("Missing integer user.id in initData")
    return user
