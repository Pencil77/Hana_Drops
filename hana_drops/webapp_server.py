"""aiohttp web server serving the Telegram Mini App and authenticated REST API."""

from __future__ import annotations

import logging
import time
from datetime import date
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiohttp import web

from .auth import InitDataError, verify_init_data
from .config import Config
from .ground_truth import (
    CARE_MILESTONES,
    DROP_ORDER_NOTE,
    MEDICATIONS,
    MED_BY_ID,
    MEDICAL_DISCLAIMER,
    POST_OP_GUIDANCE,
)
from .schedule_engine import (
    MIDNIGHT_MIN,
    build_daily_schedule,
    compressed_span_for_start,
    format_min,
    is_live_drop_window,
    now_local,
    parse_hhmm,
    recovery_day,
    round_to_5,
    scheduled_oral_doses_before_day,
    serialize_daily_schedule,
    tz_short_label,
)
from .storage import Storage

log = logging.getLogger(__name__)
WEBAPP_DIR = Path(__file__).resolve().parent.parent / "webapp"


def _build_state_payload(storage: Storage, user: dict[str, Any], target_date: str | None = None) -> dict[str, Any]:
    uid = int(user["user_id"])
    local_now = now_local(user["tz"])
    svc_date = target_date or local_now.date().isoformat()
    if not user.get("surgery_date") or user.get("onboarding_step") != "done":
        return {
            "needs_onboarding": True,
            "today": local_now.date().isoformat(),
            "user": {
                "user_id": uid,
                "first_name": user.get("first_name", ""),
                "tz": user["tz"],
                "theme_mode": user["theme_mode"],
                "large_text": bool(user["large_text"]),
            },
            "ground_truth": {
                "drop_order_note": DROP_ORDER_NOTE,
                "guidance": list(POST_OP_GUIDANCE),
                "disclaimer": MEDICAL_DISCLAIMER,
                "milestones": [
                    {"key": m.key, "day": m.day, "title": m.title, "body": m.body, "category": m.category}
                    for m in CARE_MILESTONES
                ],
                "medications": [
                    {
                        "med_id": m.med_id,
                        "name": m.name,
                        "short_name": m.short_name,
                        "kind": m.kind,
                        "role": m.role,
                        "dose_text": m.dose_text,
                        "printed_regimen": m.printed_regimen,
                        "instruction": m.instruction,
                        "safety_note": m.safety_note,
                        "default_duration_days": m.default_duration_days,
                        "duration_choices": list(m.duration_choices),
                        "is_lubricant": m.is_lubricant,
                    }
                    for m in MEDICATIONS
                ],
            },
        }

    schedule = build_daily_schedule(
        user=user,
        overrides=storage.get_overrides(uid),
        anchor_row=storage.get_anchor(uid, svc_date),
        day_logs=storage.get_day_logs(uid, svc_date),
        cumulative_counts=storage.get_cumulative_counts(uid),
        target_date=svc_date,
    )
    payload = serialize_daily_schedule(schedule, user)
    payload["needs_onboarding"] = False
    payload["now_ts"] = int(time.time())
    payload["now_min"] = local_now.hour * 60 + local_now.minute
    payload["now_time"] = format_min(local_now.hour * 60 + local_now.minute, include_next_day=False)
    payload["tz_label"] = tz_short_label(user["tz"], local_now)
    payload["is_today"] = svc_date == local_now.date().isoformat()
    payload["active_gap_pings"] = storage.get_active_gap_pings(uid, svc_date)
    payload["active_eye_pings"] = storage.get_active_eye_pings(uid, svc_date)
    return payload


def create_web_app(config: Config, storage: Storage, *, webapp_dir: Path = WEBAPP_DIR) -> web.Application:
    app = web.Application()

    def auth_user(request: web.Request) -> dict[str, Any]:
        init_data = request.headers.get("X-Telegram-Init-Data", "").strip()
        try:
            tg_user = verify_init_data(
                init_data,
                config.bot_token,
                max_age_sec=config.init_data_max_age_sec,
            )
        except InitDataError as exc:
            raise web.HTTPUnauthorized(text=str(exc)) from exc
        return storage.upsert_user(
            int(tg_user["id"]),
            first_name=str(tg_user.get("first_name", "")),
            username=str(tg_user.get("username", "")),
            default_tz=config.default_tz,
        )

    @web.middleware
    async def security_headers(request: web.Request, handler: Any) -> web.StreamResponse:
        resp = await handler(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        if request.path == "/" or request.path.startswith("/api/") or request.path.startswith("/assets/"):
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            resp.headers["Pragma"] = "no-cache"
        return resp

    app.middlewares.append(security_headers)

    async def handle_health(_: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "service": "hana-drops"})

    async def handle_index(_: web.Request) -> web.Response:
        html_text = (webapp_dir / "index.html").read_text(encoding="utf-8")
        css_p = webapp_dir / "styles.css"
        js_p = webapp_dir / "app.js"
        css_v = int(css_p.stat().st_mtime) if css_p.exists() else 1
        js_v = int(js_p.stat().st_mtime) if js_p.exists() else 1
        html_text = html_text.replace("/assets/styles.css", f"/assets/styles.css?v={css_v}")
        html_text = html_text.replace("/assets/app.js", f"/assets/app.js?v={js_v}")
        return web.Response(text=html_text, content_type="text/html", charset="utf-8")

    async def handle_state(request: web.Request) -> web.Response:
        user = auth_user(request)
        target_date = request.query.get("date")
        if target_date:
            try:
                date.fromisoformat(target_date)
            except ValueError as exc:
                raise web.HTTPBadRequest(text="Invalid date query parameter") from exc
        return web.json_response(_build_state_payload(storage, user, target_date))

    async def handle_onboarding(request: web.Request) -> web.Response:
        user = auth_user(request)
        uid = int(user["user_id"])
        body = await request.json()
        surgery_date = str(body.get("surgery_date", "")).strip()
        try:
            date.fromisoformat(surgery_date)
        except ValueError as exc:
            raise web.HTTPBadRequest(text="Invalid surgery_date (expected YYYY-MM-DD)") from exc

        tz_name = str(body.get("tz", user["tz"])).strip() or config.default_tz
        try:
            ZoneInfo(tz_name)
        except ZoneInfoNotFoundError as exc:
            raise web.HTTPBadRequest(text=f"Invalid timezone: {tz_name}") from exc

        user = storage.update_user(uid, surgery_date=surgery_date, tz=tz_name, onboarding_step="done") or user

        mode = str(body.get("mid_course_mode", "estimate")).strip()
        local_now = now_local(user["tz"])
        today_iso = local_now.date().isoformat()
        day = recovery_day(surgery_date, today_iso)
        if day > 1 and mode in ("estimate", "zero"):
            for spec in MEDICATIONS:
                if spec.kind == "drop":
                    continue
                offset = scheduled_oral_doses_before_day(spec, day, spec.default_duration_days) if mode == "estimate" else 0
                storage.set_med_override(uid, spec.med_id, taken_offset=offset)

        # Default to assuming earlier doses today were already taken (no false missed alerts).
        earlier_mode = str(body.get("earlier_today_mode", "taken")).strip()
        if earlier_mode in ("taken", "fresh"):
            cutoff_min = local_now.hour * 60 + local_now.minute - 15
            now_ts = int(time.time())
            sched = build_daily_schedule(
                user=user,
                overrides=storage.get_overrides(uid),
                anchor_row=storage.get_anchor(uid, today_iso),
                day_logs=storage.get_day_logs(uid, today_iso),
                cumulative_counts=storage.get_cumulative_counts(uid),
                target_date=today_iso,
            )
            for sess in sched.drop_sessions:
                if sess.nominal_min < cutoff_min:
                    storage.mark_notified(uid, today_iso, f"session:{sess.session_key}")
                    if earlier_mode == "taken":
                        for item in sess.items:
                            if item.status == "pending":
                                storage.log_dose(uid, today_iso, item.med_id, item.slot_index, item.nominal_min, "taken", actual_ts=now_ts, record_undo=False)
            for tab in sched.tablet_events:
                if tab.nominal_min < cutoff_min:
                    storage.mark_notified(uid, today_iso, f"tablet:{tab.med_id}:{tab.slot_index}:{tab.nominal_min}")
                    if earlier_mode == "taken" and tab.status == "pending":
                        storage.log_dose(uid, today_iso, tab.med_id, tab.slot_index, tab.nominal_min, "taken", actual_ts=now_ts, record_undo=False)

        return web.json_response(_build_state_payload(storage, user))

    async def handle_wake(request: web.Request) -> web.Response:
        user = auth_user(request)
        uid = int(user["user_id"])
        if not user.get("surgery_date"):
            raise web.HTTPBadRequest(text="Complete onboarding first")
        body = await request.json()
        local_now = now_local(user["tz"])
        svc_date = str(body.get("service_date") or local_now.date().isoformat())
        try:
            date.fromisoformat(svc_date)
        except ValueError as exc:
            raise web.HTTPBadRequest(text="Invalid service_date") from exc

        mode = str(body.get("mode", "set")).strip()
        if mode == "reset":
            storage.clear_anchor(uid, svc_date)
            return web.json_response(_build_state_payload(storage, user, svc_date))

        if mode == "now":
            start_min = round_to_5(local_now.hour * 60 + local_now.minute)
        elif "start_min" in body and body["start_min"] is not None:
            start_min = int(body["start_min"])
            if not (0 <= start_min < 1440):
                raise web.HTTPBadRequest(text="start_min must be in [0, 1439]")
        elif body.get("start_time"):
            try:
                start_min = parse_hhmm(str(body["start_time"]))
            except ValueError as exc:
                raise web.HTTPBadRequest(text=str(exc)) from exc
        else:
            raise web.HTTPBadRequest(text="Provide mode='now', mode='reset', start_min, or start_time")

        if mode == "compress":
            span_min = compressed_span_for_start(start_min)
            source = "compressed"
        else:
            span_min = int(user["span_min"])
            source = "manual"

        storage.set_anchor(uid, svc_date, start_min, span_min, source=source)
        return web.json_response(_build_state_payload(storage, user, svc_date))

    async def handle_dose(request: web.Request) -> web.Response:
        user = auth_user(request)
        uid = int(user["user_id"])
        if not user.get("surgery_date"):
            raise web.HTTPBadRequest(text="Complete onboarding first")
        body = await request.json()
        action = str(body.get("action", "")).strip()

        if action == "undo":
            storage.undo_last(uid)
            return web.json_response(_build_state_payload(storage, user))

        med_id = str(body.get("med_id", "")).strip()
        if med_id not in MED_BY_ID:
            raise web.HTTPBadRequest(text="Unknown med_id")
        slot_index = int(body.get("slot_index", 0))
        local_now = now_local(user["tz"])
        svc_date = str(body.get("service_date") or local_now.date().isoformat())
        try:
            date.fromisoformat(svc_date)
        except ValueError as exc:
            raise web.HTTPBadRequest(text="Invalid service_date") from exc

        was_first_taken = storage.count_taken_for_date(uid, svc_date) == 0
        existing_anchor = storage.get_anchor(uid, svc_date)
        before_sched = build_daily_schedule(
            user=user,
            overrides=storage.get_overrides(uid),
            anchor_row=existing_anchor,
            day_logs=storage.get_day_logs(uid, svc_date),
            cumulative_counts=storage.get_cumulative_counts(uid),
            target_date=svc_date,
        )

        scheduled_min = before_sched.anchor.start_min
        owning_sess = None
        for sess in before_sched.drop_sessions:
            for item in sess.items:
                if item.med_id == med_id and item.slot_index == slot_index:
                    scheduled_min = item.nominal_min
                    owning_sess = sess
        for tab in before_sched.tablet_events:
            if tab.med_id == med_id and tab.slot_index == slot_index:
                scheduled_min = tab.nominal_min

        now_ts = int(time.time())
        if action == "taken":
            storage.log_dose(uid, svc_date, med_id, slot_index, scheduled_min, "taken", actual_ts=now_ts)
        elif action == "already_taken":
            storage.log_dose(uid, svc_date, med_id, slot_index, scheduled_min, "taken", actual_ts=now_ts)
        elif action == "skipped":
            storage.log_dose(uid, svc_date, med_id, slot_index, scheduled_min, "skipped", actual_ts=now_ts)
        elif action == "reset":
            storage.reset_dose(uid, svc_date, med_id, slot_index)
        elif action == "snooze":
            mins = max(1, min(240, int(body.get("minutes", 15))))
            storage.log_dose(
                uid, svc_date, med_id, slot_index, scheduled_min, "snoozed",
                actual_ts=now_ts, snooze_until_ts=now_ts + mins * 60,
            )
        else:
            raise web.HTTPBadRequest(text="action must be taken, already_taken, skipped, reset, snooze, or undo")

        # Schedule eyes-closed "open eyes" ping (for EVERY drop) + next-drop gap ping if another drop remains.
        if action in ("taken", "skipped") and owning_sess:
            after_sched = build_daily_schedule(
                user=user,
                overrides=storage.get_overrides(uid),
                anchor_row=existing_anchor,
                day_logs=storage.get_day_logs(uid, svc_date),
                cumulative_counts=storage.get_cumulative_counts(uid),
                target_date=svc_date,
            )
            updated_sess = next(
                (s for s in after_sched.drop_sessions if s.session_key == owning_sess.session_key), None
            )
            gap = int(user["drop_gap_min"])
            hold_sec = int(user.get("drop_hold_sec", 7))
            eye_min = int(user.get("eye_close_min", 3))
            base_ts = now_ts + hold_sec
            nxt = updated_sess.first_pending if updated_sess else None
            next_due_ts: int | None = None
            # Only explicit "taken" (Apply Now) within the LIVE session window schedules
            # hold/eyes-closed + next-drop gap pings. Retroactive morning/past check-offs never ping!
            now_min = local_now.hour * 60 + local_now.minute
            live_window = (
                local_now.date().isoformat() == svc_date
                and is_live_drop_window(scheduled_min, now_min)
            )
            if action == "taken" and live_window:
                if nxt and int(user["step_gap_pings"]):
                    next_due_ts = base_ts + gap * 60
                    storage.schedule_gap_ping(
                        uid, svc_date, updated_sess.session_key, nxt.med_id, nxt.slot_index, next_due_ts
                    )
                storage.schedule_eye_open_ping(
                    uid, svc_date, med_id, slot_index,
                    hold_until_ts=base_ts,
                    due_ts=base_ts + eye_min * 60,
                    next_med_id=nxt.med_id if nxt else None,
                    next_due_ts=next_due_ts,
                )

        payload = _build_state_payload(storage, user, svc_date)
        payload["timer_started"] = bool(action == "taken" and owning_sess and local_now.date().isoformat() == svc_date and is_live_drop_window(scheduled_min, local_now.hour * 60 + local_now.minute))
        # Mirror bot behavior: suggest confirmation BEFORE shifting on late first morning drop (within 6h).
        if action == "taken" and was_first_taken and existing_anchor is None:
            now_min = local_now.hour * 60 + local_now.minute
            default_start = int(user["default_start_min"])
            if local_now.date().isoformat() == svc_date and (default_start + 20) <= now_min <= (default_start + 360):
                shift_min = round_to_5(now_min)
                span_min = int(user["span_min"])
                c_span = compressed_span_for_start(shift_min)
                payload["suggest_shift"] = {
                    "service_date": svc_date,
                    "start_min": shift_min,
                    "start_time": format_min(shift_min, include_next_day=False),
                    "end_time": format_min(shift_min + span_min),
                    "crosses_midnight": (shift_min + span_min) > MIDNIGHT_MIN,
                    "compressed_end_time": format_min(shift_min + c_span, include_next_day=False),
                }
        return web.json_response(payload)

    async def handle_med_override(request: web.Request) -> web.Response:
        user = auth_user(request)
        uid = int(user["user_id"])
        body = await request.json()
        med_id = str(body.get("med_id", "")).strip()
        if med_id not in MED_BY_ID:
            raise web.HTTPBadRequest(text="Unknown med_id")
        spec = MED_BY_ID[med_id]

        dur = body.get("duration_days")
        if dur is not None:
            dur = int(dur)
            if not (1 <= dur <= 365):
                raise web.HTTPBadRequest(text="duration_days must be between 1 and 365")
        offset = body.get("taken_offset")
        if offset is not None:
            offset = max(0, min(100, int(offset)))
        paused = body.get("paused")
        if paused is not None:
            paused = bool(paused)
        note = body.get("custom_note")

        storage.set_med_override(
            uid,
            spec.med_id,
            duration_days=dur,
            taken_offset=offset,
            paused=paused,
            custom_note=str(note) if note is not None else None,
        )
        return web.json_response(_build_state_payload(storage, user))

    async def handle_settings(request: web.Request) -> web.Response:
        user = auth_user(request)
        uid = int(user["user_id"])
        body = await request.json()
        updates: dict[str, Any] = {}

        if "surgery_date" in body and body["surgery_date"]:
            sd = str(body["surgery_date"]).strip()
            try:
                date.fromisoformat(sd)
            except ValueError as exc:
                raise web.HTTPBadRequest(text="Invalid surgery_date") from exc
            updates["surgery_date"] = sd
            updates["onboarding_step"] = "done"

        if "tz" in body and body["tz"]:
            tz_name = str(body["tz"]).strip()
            try:
                ZoneInfo(tz_name)
            except ZoneInfoNotFoundError as exc:
                raise web.HTTPBadRequest(text="Invalid timezone") from exc
            updates["tz"] = tz_name

        if "default_start_time" in body and body["default_start_time"]:
            try:
                updates["default_start_min"] = parse_hhmm(str(body["default_start_time"]))
            except ValueError as exc:
                raise web.HTTPBadRequest(text=str(exc)) from exc

        if "drop_gap_min" in body:
            gap = int(body["drop_gap_min"])
            if gap not in (3, 5, 10):
                raise web.HTTPBadRequest(text="drop_gap_min must be 3, 5, or 10")
            updates["drop_gap_min"] = gap

        if "drop_hold_sec" in body:
            hold = int(body["drop_hold_sec"])
            if hold not in (5, 7, 10, 15):
                raise web.HTTPBadRequest(text="drop_hold_sec must be 5, 7, 10, or 15")
            updates["drop_hold_sec"] = hold

        if "eye_close_min" in body:
            eye_m = int(body["eye_close_min"])
            if not (1 <= eye_m <= 10):
                raise web.HTTPBadRequest(text="eye_close_min must be between 1 and 10")
            updates["eye_close_min"] = eye_m

        if "cyclosporine_brand" in body and body["cyclosporine_brand"] in ("cequa", "cizia"):
            updates["cyclosporine_brand"] = body["cyclosporine_brand"]

        if "step_gap_pings" in body:
            updates["step_gap_pings"] = 1 if body["step_gap_pings"] else 0

        if "theme_mode" in body and body["theme_mode"] in ("comfort_dark", "soft_light", "auto"):
            updates["theme_mode"] = body["theme_mode"]

        if "large_text" in body:
            updates["large_text"] = 1 if body["large_text"] else 0

        if "paused" in body:
            updates["paused"] = 1 if body["paused"] else 0

        user = storage.update_user(uid, **updates) or user
        return web.json_response(_build_state_payload(storage, user))

    app.router.add_get("/health", handle_health)
    app.router.add_get("/", handle_index)
    app.router.add_get("/api/state", handle_state)
    app.router.add_post("/api/onboarding", handle_onboarding)
    app.router.add_post("/api/wake", handle_wake)
    app.router.add_post("/api/dose", handle_dose)
    app.router.add_post("/api/med-override", handle_med_override)
    app.router.add_post("/api/settings", handle_settings)
    if webapp_dir.exists():
        app.router.add_static("/assets", webapp_dir)
    return app
