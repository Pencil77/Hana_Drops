"""Background reminder scheduler with restart-safe idempotency and catch-up grouping."""

from __future__ import annotations

import asyncio
import html
import logging
import time
from datetime import timedelta
from typing import Any

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import Forbidden, TelegramError

from .bot import (
    MED_TO_CODE,
    _date_code,
    format_session_card,
    format_tablet_card,
)
from .ground_truth import MED_BY_ID
from .schedule_engine import (
    _cyclosporine_display,
    build_daily_schedule,
    local_ts_for_service_min,
    now_local,
)
from .storage import Storage

log = logging.getLogger(__name__)


async def _safe_send(
    bot: Bot,
    user_id: int,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> int | None:
    try:
        msg = await bot.send_message(
            chat_id=user_id,
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
        )
        return msg.message_id
    except Forbidden:
        log.info("User %s blocked bot; skipping send.", user_id)
        return None
    except TelegramError as exc:
        log.warning("Telegram send error for user %s: %s", user_id, exc)
        return None


async def run_scheduler_tick(
    bot: Bot,
    storage: Storage,
    *,
    missed_grace_min: int = 45,
    now_ts: int | None = None,
    webapp_url: str = "",
) -> int:
    """Process one scheduling tick across all active users. Returns messages sent."""
    ts = int(time.time()) if now_ts is None else now_ts
    sent_count = 0

    # 0. "You can open your eyes now!" pings (after hold buffer + eyes-closed timer).
    for ep in storage.list_due_eye_pings(ts):
        uid = int(ep["user_id"])
        svc_date = ep["service_date"]
        med_id = ep["med_id"]
        slot_idx = int(ep["slot_index"])
        storage.mark_eye_ping_sent(uid, svc_date, med_id, slot_idx)

        user = storage.get_user(uid)
        if not user or user.get("paused"):
            continue
        # Never send a stale "open your eyes now!" alert (>2 min late) or for an undone dose.
        if ts - int(ep["due_ts"]) > 120:
            continue
        dose_row = storage.get_day_logs(uid, svc_date).get((med_id, slot_idx))
        if not dose_row or dose_row.get("status") != "taken":
            continue
        spec = MED_BY_ID[med_id]
        disp_name, disp_short, _ = _cyclosporine_display(spec, str(user.get("cyclosporine_brand") or "cequa"))
        eye_min = int(user.get("eye_close_min", 3))
        next_line = ""
        nxt_id = ep.get("next_med_id")
        nxt_due = ep.get("next_due_ts")
        if nxt_id and nxt_id in MED_BY_ID and nxt_due:
            nxt_spec = MED_BY_ID[nxt_id]
            _, nxt_short, _ = _cyclosporine_display(nxt_spec, str(user.get("cyclosporine_brand") or "cequa"))
            rem_sec = max(0, int(nxt_due) - ts)
            nxt_name = html.escape(nxt_short)
            if rem_sec <= 15:
                next_line = f"\n💧 <b>{nxt_name}</b> is ready now."
            else:
                rem_min = max(1, round(rem_sec / 60))
                next_line = f"\n⏳ Next drop (<b>{nxt_name}</b>) in ~{rem_min} min."
        msg_id = await _safe_send(
            bot,
            uid,
            f"👀 <b>You can open your eyes now!</b>\n"
            f"<i>Finished {html.escape(disp_short)} — {eye_min} min rest done.</i>{next_line}",
        )
        if msg_id is not None:
            sent_count += 1

    # 1. Step-by-step next-drop follow-up pings (from multi-drop sessions).
    for gp in storage.list_due_gap_pings(ts):
        uid = int(gp["user_id"])
        svc_date = gp["service_date"]
        med_id = gp["next_med_id"]
        slot_idx = int(gp["next_slot_index"])
        session_key = gp["session_key"]
        storage.mark_gap_ping_sent(uid, svc_date, session_key, med_id)

        user = storage.get_user(uid)
        if not user or user.get("paused"):
            continue
        # Never fire a stale gap ping (e.g. overdue after downtime or from an obsolete past session).
        if ts - int(gp["due_ts"]) > 15 * 60:
            continue

        day_logs = storage.get_day_logs(uid, svc_date)
        existing = day_logs.get((med_id, slot_idx))
        if existing and existing.get("status") in ("taken", "skipped"):
            continue

        hold_sec = int(user.get("drop_hold_sec", 7))
        eye_min = int(user.get("eye_close_min", 3))
        gap_min = int(user.get("drop_gap_min", 5))
        cyclo_brand = str(user.get("cyclosporine_brand") or "cequa")
        sched = build_daily_schedule(
            user=user,
            overrides=storage.get_overrides(uid),
            anchor_row=storage.get_anchor(uid, svc_date),
            day_logs=day_logs,
            cumulative_counts=storage.get_cumulative_counts(uid),
            target_date=svc_date,
        )
        sess = next((s for s in sched.drop_sessions if s.session_key == session_key), None)
        if sess and sess.first_pending:
            text, kb = format_session_card(
                sess,
                gap_min,
                recovery_day_num=sched.recovery_day,
                cyclosporine_brand=cyclo_brand,
                hold_sec=hold_sec,
                eye_close_min=eye_min,
            )
            nxt_name = html.escape(sess.first_pending.short_name)
            text = (
                f"⏰ <b>Quick check-in — did you take {nxt_name} yet?</b>\n"
                f"<i>If you already applied it, tap <b>Already took</b>. Otherwise tap <b>Apply</b> below.</i>\n\n{text}"
            )
        else:
            spec = MED_BY_ID[med_id]
            extra = f"\n<i>{html.escape(spec.instruction)}</i>" if spec.instruction else ""
            dc = _date_code(svc_date)
            mc = MED_TO_CODE[med_id]
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(f"💧 Apply {spec.short_name} ({hold_sec}s → {eye_min}m)", callback_data=f"d:t:{dc}:{mc}:{slot_idx}")],
                [
                    InlineKeyboardButton("✅ Already took", callback_data=f"d:a:{dc}:{mc}:{slot_idx}"),
                    InlineKeyboardButton("⏰ Postpone", callback_data=f"d:p:{dc}:{mc}:{slot_idx}"),
                    InlineKeyboardButton("⏭ Skip", callback_data=f"d:s:{dc}:{mc}:{slot_idx}"),
                ],
            ])
            text = (
                f"⏰ <b>Quick check-in — did you take {html.escape(spec.short_name)} yet?</b>\n"
                f"💧 {html.escape(spec.name)} — {html.escape(spec.dose_text)}{extra}\n"
                f"<i>Tap <b>Already took</b> if done, or <b>Apply</b> to start {hold_sec}s hold → {eye_min}m eyes closed.</i>"
            )
        msg_id = await _safe_send(bot, uid, text, reply_markup=kb)
        if msg_id is not None:
            sent_count += 1

    # 2. Snooze / Postpone follow-ups.
    for row in storage.list_due_snoozes(ts):
        uid = int(row["user_id"])
        storage.clear_snooze_trigger(int(row["id"]))
        user = storage.get_user(uid)
        if not user or user.get("paused"):
            continue
        if row.get("snooze_until_ts") and (ts - int(row["snooze_until_ts"])) > 30 * 60:
            continue
        med_id = row["med_id"]
        slot_idx = int(row["slot_index"])
        svc_date = row["service_date"]
        spec = MED_BY_ID[med_id]
        disp_name, disp_short, _ = _cyclosporine_display(spec, str(user.get("cyclosporine_brand") or "cequa"))
        dc = _date_code(svc_date)
        mc = MED_TO_CODE[med_id]
        icon = "💧" if spec.kind == "drop" else "💊"
        hold_sec = int(user.get("drop_hold_sec", 7))
        eye_min = int(user.get("eye_close_min", 3))
        primary_label = (
            f"💧 Apply {disp_short} ({hold_sec}s → {eye_min}m)"
            if spec.kind == "drop"
            else f"✅ Taken {disp_short}"
        )
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(primary_label, callback_data=f"d:t:{dc}:{mc}:{slot_idx}")],
            [
                InlineKeyboardButton("✅ Already took", callback_data=f"d:a:{dc}:{mc}:{slot_idx}"),
                InlineKeyboardButton("⏰ Postpone", callback_data=f"d:p:{dc}:{mc}:{slot_idx}"),
                InlineKeyboardButton("⏭ Skip", callback_data=f"d:s:{dc}:{mc}:{slot_idx}"),
            ],
        ])
        msg_id = await _safe_send(
            bot,
            uid,
            f"{icon} <b>Postponed reminder:</b> {html.escape(disp_name)} — {html.escape(spec.dose_text)}",
            reply_markup=kb,
        )
        if msg_id is not None:
            sent_count += 1

    # 3. Scheduled sessions, tablets, and daily care milestones.
    for user in storage.list_active_users():
        uid = int(user["user_id"])
        tz_name = user["tz"]
        from datetime import datetime, timezone
        local_dt = now_local(tz_name, datetime.fromtimestamp(ts, tz=timezone.utc))
        today = local_dt.date()
        # Check yesterday too in case yesterday's anchor crossed midnight (e.g. 14:00 -> 02:00).
        candidate_dates = [(today - timedelta(days=1)).isoformat(), today.isoformat()]
        overrides = storage.get_overrides(uid)
        cum_counts = storage.get_cumulative_counts(uid)

        for svc_date in candidate_dates:
            anchor_row = storage.get_anchor(uid, svc_date)
            if svc_date != today.isoformat():
                if not anchor_row or (int(anchor_row["start_min"]) + int(anchor_row["span_min"])) <= 1440:
                    continue

            schedule = build_daily_schedule(
                user=user,
                overrides=overrides,
                anchor_row=anchor_row,
                day_logs=storage.get_day_logs(uid, svc_date),
                cumulative_counts=cum_counts,
                target_date=svc_date,
            )
            if schedule.recovery_day < 1:
                continue

            stale_items: list[str] = []
            joined_ts = int(user.get("created_at") or 0)

            # Drop sessions
            for session in schedule.drop_sessions:
                if session.all_done:
                    continue
                due_ts = local_ts_for_service_min(svc_date, session.nominal_min, tz_name)
                if ts < due_ts:
                    continue
                event_key = f"session:{session.session_key}"
                if storage.was_notified(uid, svc_date, event_key):
                    continue
                # Never nag about or mark "missed" any dose scheduled before the user joined.
                if joined_ts and due_ts < joined_ts - 60:
                    storage.mark_notified(uid, svc_date, event_key)
                    continue
                if ts - due_ts > missed_grace_min * 60:
                    if storage.mark_notified(uid, svc_date, event_key):
                        stale_items.append(f"💧 {session.nominal_time} drops")
                    continue
                if storage.mark_notified(uid, svc_date, event_key):
                    text, kb = format_session_card(
                        session,
                        int(user["drop_gap_min"]),
                        recovery_day_num=schedule.recovery_day,
                        cyclosporine_brand=str(user.get("cyclosporine_brand") or "cequa"),
                        hold_sec=int(user.get("drop_hold_sec", 7)),
                        eye_close_min=int(user.get("eye_close_min", 3)),
                    )
                    msg_id = await _safe_send(bot, uid, text, reply_markup=kb)
                    if msg_id is not None:
                        sent_count += 1

            # Tablets & capsules
            summary_by_id = {s.med_id: s for s in schedule.summaries}
            for tab in schedule.tablet_events:
                if tab.status in ("taken", "skipped"):
                    continue
                due_ts = local_ts_for_service_min(svc_date, tab.nominal_min, tz_name)
                if ts < due_ts:
                    continue
                # Key once per slot per day so shifting wake time / updating meal defaults
                # never re-sends the same tablet reminder multiple times in one day.
                event_key = f"tablet:{tab.med_id}:{tab.slot_index}"
                if storage.was_notified(uid, svc_date, event_key):
                    continue
                if joined_ts and due_ts < joined_ts - 60:
                    storage.mark_notified(uid, svc_date, event_key)
                    continue
                if ts - due_ts > missed_grace_min * 60:
                    if storage.mark_notified(uid, svc_date, event_key):
                        stale_items.append(f"💊 {tab.short_name}")
                    continue
                if storage.mark_notified(uid, svc_date, event_key):
                    rem = summary_by_id[tab.med_id].remaining if tab.med_id in summary_by_id else None
                    text, kb = format_tablet_card(tab, rem)
                    msg_id = await _safe_send(bot, uid, text, reply_markup=kb)
                    if msg_id is not None:
                        sent_count += 1

            # One compact catch-up card instead of spamming multiple overdue reminders.
            if stale_items:
                dc = _date_code(svc_date)
                kb = InlineKeyboardMarkup([[
                    InlineKeyboardButton("🌅 Shift Wake", callback_data=f"wk:{dc}"),
                ]])
                msg_id = await _safe_send(
                    bot,
                    uid,
                    "⏰ <b>Missed window catch-up</b>\n"
                    f"Skipped alerts for: {', '.join(html.escape(x) for x in stale_items)}.\n"
                    "Tap /today to check off any doses or shift your wake window.",
                    reply_markup=kb,
                )
                if msg_id is not None:
                    sent_count += 1

            # Gentle once-daily milestone tip at anchor start (only on today).
            if svc_date == today.isoformat() and schedule.care_milestones:
                due_ts = local_ts_for_service_min(svc_date, schedule.anchor.start_min, tz_name)
                if ts >= due_ts:
                    for milestone in schedule.care_milestones:
                        ev_key = f"care:{milestone.key}"
                        if storage.mark_notified(uid, svc_date, ev_key):
                            msg_id = await _safe_send(
                                bot,
                                uid,
                                f"🩺 <b>{html.escape(milestone.title)}</b>\n{html.escape(milestone.body)}",
                            )
                            if msg_id is not None:
                                sent_count += 1

    return sent_count


async def scheduler_loop(
    bot: Bot,
    storage: Storage,
    interval_sec: float = 15.0,
    missed_grace_min: int = 45,
    webapp_url: str = "",
) -> None:
    log.info("Scheduler loop started (interval=%.1fs, grace=%dm)", interval_sec, missed_grace_min)
    while True:
        try:
            await run_scheduler_tick(
                bot,
                storage,
                missed_grace_min=missed_grace_min,
                webapp_url=webapp_url,
            )
        except asyncio.CancelledError:
            log.info("Scheduler loop cancelled.")
            raise
        except Exception:
            log.exception("Unexpected error in scheduler tick")
        await asyncio.sleep(interval_sec)
