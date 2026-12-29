"""Security tests for Telegram WebApp initData HMAC-SHA256 verification."""

import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest

from hana_drops.auth import InitDataError, verify_init_data

BOT_TOKEN = "123456:TEST_TOKEN_NOT_REAL"


def make_init_data(user_id: int, *, auth_date: int | None = None, token: str = BOT_TOKEN) -> str:
    pairs = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAEAA123",
        "user": json.dumps({"id": user_id, "first_name": "Friend", "username": "friend"}),
    }
    check = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    sig = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    pairs["hash"] = sig
    return urlencode(pairs)


def test_valid_init_data():
    raw = make_init_data(42)
    user = verify_init_data(raw, BOT_TOKEN)
    assert user["id"] == 42


def test_tampered_init_data_rejected():
    raw = make_init_data(42).replace("42", "99")
    with pytest.raises(InitDataError):
        verify_init_data(raw, BOT_TOKEN)


def test_expired_init_data_rejected():
    raw = make_init_data(42, auth_date=int(time.time()) - 90000)
    with pytest.raises(InitDataError):
        verify_init_data(raw, BOT_TOKEN, max_age_sec=86400)


def test_wrong_bot_token_rejected():
    raw = make_init_data(42, token="999999:OTHER_TOKEN")
    with pytest.raises(InitDataError):
        verify_init_data(raw, BOT_TOKEN)
