"""Integration tests for the Mini App aiohttp REST API and multi-user isolation."""

import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import urlencode

from aiohttp.test_utils import TestClient, TestServer

from hana_drops.config import Config
from hana_drops.storage import Storage
from hana_drops.webapp_server import create_web_app

TEST_TOKEN = "777777:API_TEST_TOKEN"


def _auth_header(user_id: int, first_name: str = "User") -> dict[str, str]:
    pairs = {
        "auth_date": str(int(time.time())),
        "user": json.dumps({"id": user_id, "first_name": first_name}),
    }
    check = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs))
    secret = hmac.new(b"WebAppData", TEST_TOKEN.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return {"X-Telegram-Init-Data": urlencode(pairs)}


async def test_webapp_api_full_flow_and_isolation(tmp_path: Path):
    cfg = Config(
        bot_token=TEST_TOKEN,
        webapp_url="https://example.invalid",
        db_path=tmp_path / "api.db",
        host="127.0.0.1",
        port=0,
        default_tz="Asia/Kolkata",
    )
    st = Storage(cfg.db_path)
    app = create_web_app(cfg, st)
    async with TestClient(TestServer(app)) as client:
        # Health & static index
        r = await client.get("/health")
        assert r.status == 200
        assert (await r.json())["status"] == "ok"
        r = await client.get("/")
        assert r.status == 200
        assert "Hana Drops" in await r.text()

        # Unauthenticated API must fail 401
        r = await client.get("/api/state")
        assert r.status == 401

        h1 = _auth_header(1, "Sultan")
        h2 = _auth_header(2, "Friend")

        # User 1 needs onboarding initially
        r = await client.get("/api/state", headers=h1)
        assert r.status == 200
        assert (await r.json())["needs_onboarding"] is True

        # Onboard user 1 today with fresh earlier-today mode, and user 2 two days ago (default earlier_today_mode='taken')
        r = await client.post(
            "/api/onboarding",
            headers=h1,
            json={"surgery_date": "2026-12-29", "tz": "Asia/Kolkata", "earlier_today_mode": "fresh"},
        )
        assert r.status == 200
        s1 = await r.json()
        assert s1["needs_onboarding"] is False
        assert s1["progress"]["taken"] == 0

        r = await client.post(
            "/api/onboarding",
            headers=h2,
            json={"surgery_date": "2026-12-27", "tz": "Asia/Kolkata", "mid_course_mode": "estimate"},
        )
        assert r.status == 200
        assert (await r.json())["user"]["surgery_date"] == "2026-12-27"

        # Shift user 1 wake time to 10:30 — user 2 stays at 09:00!
        from hana_drops.schedule_engine import now_local
        local_now = now_local("Asia/Kolkata")
        today_iso = local_now.date().isoformat()
        now_min = local_now.hour * 60 + local_now.minute

        r = await client.post("/api/wake", headers=h1, json={"mode": "set", "start_min": 630, "service_date": "2026-12-29"})
        assert r.status == 200
        assert (await r.json())["anchor"]["start_time"] == "10:30"
        assert (await r.json())["anchor"]["end_time"] == "22:30"

        r = await client.get("/api/state?date=2026-12-29", headers=h2)
        assert (await r.json())["anchor"]["start_time"] == "09:00"

        # Logging a PAST date's morning drop must NOT start eyes-closed or gap pings!
        r = await client.post(
            "/api/dose",
            headers=h1,
            json={"med_id": "vigamox", "slot_index": 0, "action": "taken", "service_date": "2026-12-29"},
        )
        assert r.status == 200
        past_d1 = await r.json()
        assert past_d1["timer_started"] is False
        assert past_d1["active_gap_pings"] == []
        assert past_d1["active_eye_pings"] == []

        # Anchor today right at current IST time and log Vigamox slot 0 -> starts live eye + gap pings!
        r = await client.post("/api/wake", headers=h1, json={"mode": "set", "start_min": now_min, "service_date": today_iso})
        assert r.status == 200
        r = await client.post(
            "/api/dose",
            headers=h1,
            json={"med_id": "vigamox", "slot_index": 0, "action": "taken", "service_date": today_iso},
        )
        assert r.status == 200
        d1 = await r.json()
        assert d1["timer_started"] is True
        assert d1["progress"]["taken"] == 1
        assert len(d1["active_gap_pings"]) == 1
        assert d1["active_gap_pings"][0]["next_med_id"] == "flurisone"
        assert len(d1["active_eye_pings"]) == 1
        assert d1["active_eye_pings"][0]["med_id"] == "vigamox"
        assert d1["active_eye_pings"][0]["due_ts"] - d1["active_eye_pings"][0]["hold_until_ts"] == 180

        # Override Cequa duration for user 1 to 180d & customize hold/eyes-closed timers & theme
        r = await client.post("/api/med-override", headers=h1, json={"med_id": "cequa", "duration_days": 180})
        assert r.status == 200
        cequa = next(m for m in (await r.json())["summaries"] if m["med_id"] == "cequa")
        assert cequa["duration_days"] == 180

        r = await client.post(
            "/api/settings",
            headers=h1,
            json={"theme_mode": "soft_light", "large_text": True, "drop_hold_sec": 10, "eye_close_min": 4},
        )
        assert r.status == 200
        u1 = (await r.json())["user"]
        assert u1["theme_mode"] == "soft_light"
        assert u1["large_text"] is True
        assert u1["drop_hold_sec"] == 10
        assert u1["eye_close_min"] == 4
    st.close()
