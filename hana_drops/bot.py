"""Telegram Bot UI, onboarding wizard, commands, and inline dose actions."""

from __future__ import annotations

import calendar
import html
import logging
import time
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonWebApp,
    Update,
    WebAppInfo,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .config import Config
from .ground_truth import (
    CARE_MILESTONES,
    DEFAULT_SPAN_MIN,
    DEFAULT_START_MIN,
    DROP_ORDER_NOTE,
    MEDICATIONS,
    MED_BY_ID,
    MEDICAL_DISCLAIMER,
    POST_OP_GUIDANCE,
)
from .schedule_engine import (
    DailySchedule,
    DropSession,
    MIDNIGHT_MIN,
    ScheduledDose,
    build_daily_schedule,
    compressed_span_for_start,
    compute_summaries,
    format_ground_truth_overview,
    format_min,
    is_live_drop_window,
    now_local,
    parse_hhmm,
    pick_current_drop_session,
    recovery_day,
    round_to_5,
    scheduled_oral_doses_before_day,
    tz_short_label,
)
from .storage import Storage

log = logging.getLogger(__name__)

# Short codes keep Telegram callback_data comfortably under 64 bytes.
MED_TO_CODE = {
    "vigamox": "vg",
    "flurisone": "fl",
    "nevanac": "nv",
    "cequa": "cq",
    "trehalube": "tr",
    "ducira_gel": "dg",
    "hifenac_p": "hp",
    "limcee": "lm",
    "biodee_60k": "bd",
}
CODE_TO_MED = {v: k for k, v in MED_TO_CODE.items()}


def _date_code(service_date: str) -> str:
    return service_date.replace("-", "")[2:]  # YYMMDD


def _from_date_code(code: str) -> str:
    return f"20{code[0:2]}-{code[2:4]}-{code[4:6]}"


def _webapp_button(webapp_url: str, label: str = "📱 Open Hana Drops") -> InlineKeyboardButton | None:
    if webapp_url.startswith("https://"):
        return InlineKeyboardButton(label, web_app=WebAppInfo(url=webapp_url))
    return None


def _build_schedule_for_date(storage: Storage, user: dict[str, Any], target_date: str) -> DailySchedule:
    uid = int(user["user_id"])
    return build_daily_schedule(
        user=user,
        overrides=storage.get_overrides(uid),
        anchor_row=storage.get_anchor(uid, target_date),
        day_logs=storage.get_day_logs(uid, target_date),
        cumulative_counts=storage.get_cumulative_counts(uid),
        target_date=target_date,
    )


def _postpone_picker_keyboard(dc: str, mc: str, si: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("5m", callback_data=f"d:z:{dc}:{mc}:{si}:5"),
            InlineKeyboardButton("10m", callback_data=f"d:z:{dc}:{mc}:{si}:10"),
            InlineKeyboardButton("15m", callback_data=f"d:z:{dc}:{mc}:{si}:15"),
            InlineKeyboardButton("30m", callback_data=f"d:z:{dc}:{mc}:{si}:30"),
        ],
        [
            InlineKeyboardButton("45m", callback_data=f"d:z:{dc}:{mc}:{si}:45"),
            InlineKeyboardButton("1h", callback_data=f"d:z:{dc}:{mc}:{si}:60"),
            InlineKeyboardButton("2h", callback_data=f"d:z:{dc}:{mc}:{si}:120"),
            InlineKeyboardButton("Custom", callback_data=f"d:c:{dc}:{mc}:{si}"),
        ],
        [InlineKeyboardButton("← Back", callback_data=f"d:b:{dc}:{mc}:{si}")],
    ])


def _parse_minutes_input(raw: str) -> int | None:
    """Parse user-entered postpone duration like '20', '45m', or '1h' (1..240 min)."""
    text = raw.strip().lower().replace(" ", "")
    if not text:
        return None
    if text.endswith("h") and text[:-1].isdigit():
        mins = int(text[:-1]) * 60
    elif text.endswith("min") and text[:-3].isdigit():
        mins = int(text[:-3])
    elif text.endswith("m") and text[:-1].isdigit():
        mins = int(text[:-1])
    elif text.isdigit():
        mins = int(text)
    else:
        return None
    return mins if 1 <= mins <= 240 else None


def format_session_card(
    session: DropSession,
    drop_gap_min: int,
    *,
    recovery_day_num: int = 1,
    cyclosporine_brand: str = "cequa",
    hold_sec: int = 7,
    eye_close_min: int = 3,
) -> tuple[str, InlineKeyboardMarkup]:
    next_item = session.first_pending
    header = f"💧 <b>Eye Drop Session · {session.nominal_time}</b>"
    if len(session.items) > 1:
        header += f" <i>({len(session.items)} drops, {drop_gap_min} min apart)</i>"

    lines = [header]
    for item in session.items:
        mark = "✅" if item.status == "taken" else "⏭" if item.status == "skipped" else "⏰" if item.status == "snoozed" else "○"
        extra = ""
        if item.med_id == "flurisone":
            extra = " · <i>shake well</i>"
        elif item.med_id == "nevanac":
            extra = " · <i>shake if instructed</i>"
        elif item.med_id == "ducira_gel":
            extra = " · <i>kajal/last</i>"
        elif item.is_lubricant and len(session.items) > 1:
            extra = " · <i>last</i>"
        tag = f"<b>{html.escape(item.short_name)}</b>" if item == next_item else html.escape(item.short_name)
        lines.append(f"{mark} {item.guided_time}  {tag}{extra}")

    rows: list[list[InlineKeyboardButton]] = []
    if next_item:
        dc = _date_code(session.service_date)
        mc = MED_TO_CODE[next_item.med_id]
        si = next_item.slot_index
        lines.append("")
        lines.append(f"Next: <b>{html.escape(next_item.name)}</b> — {html.escape(next_item.dose_text)}")
        if next_item.med_id == "ducira_gel":
            lines.append("<i>Pull lower eyelid gently and apply like kajal.</i>")
        lines.append(
            f"<i>Tap below when bottle is in hand: {hold_sec}s apply → {eye_close_min}m eyes closed ping → next drop at {drop_gap_min}m.</i>"
        )
        rows.append([
            InlineKeyboardButton(
                f"💧 Apply {next_item.short_name} ({hold_sec}s → {eye_close_min}m)",
                callback_data=f"d:t:{dc}:{mc}:{si}",
            ),
        ])
        rows.append([
            InlineKeyboardButton("✅ Already took", callback_data=f"d:a:{dc}:{mc}:{si}"),
            InlineKeyboardButton("⏰ Postpone", callback_data=f"d:p:{dc}:{mc}:{si}"),
            InlineKeyboardButton("⏭ Skip", callback_data=f"d:s:{dc}:{mc}:{si}"),
        ])
        # Day 6+ bottle-lifecycle buttons (contact lens removal phase)
        if recovery_day_num >= 6:
            if next_item.med_id == "nevanac":
                rows.append([InlineKeyboardButton("🏁 Nevanac finished — stop", callback_data=f"fin:nv:{dc}")])
            elif next_item.med_id == "cequa" and cyclosporine_brand != "cizia":
                rows.append([InlineKeyboardButton("🔄 Switched to Cizia (no fridge)", callback_data=f"sw:cizia:{dc}")])
            elif next_item.med_id == "ducira_gel":
                rows.append([InlineKeyboardButton("🏁 Ducira tube finished — stop", callback_data=f"fin:dg:{dc}")])
    else:
        lines.append("")
        lines.append("✨ <b>Session complete!</b>")

    return "\n".join(lines), InlineKeyboardMarkup(rows)


def format_tablet_card(dose: ScheduledDose, remaining_now: int | None) -> tuple[str, InlineKeyboardMarkup]:
    icon = "🟡" if dose.kind == "capsule" else "💊"
    rem = remaining_now if remaining_now is not None else (dose.remaining_after_done or 0)
    unit = "capsule" if dose.kind == "capsule" else "tablet"
    unit_p = f"{unit}{'s' if rem != 1 else ''}"
    status_line = ""
    if dose.status == "taken":
        status_line = f"\n✅ Taken · <b>{rem} {unit_p} remaining</b>"
    elif dose.status == "skipped":
        status_line = f"\n⏭ Skipped · <b>{rem} {unit_p} remaining</b>"
    else:
        dose_label = f"Dose <b>{dose.dose_number} of {dose.total_doses}</b>" if dose.total_doses else ""
        after = dose.remaining_after_done if dose.remaining_after_done is not None else rem
        after_p = f"{unit}{'s' if after != 1 else ''}"
        status_line = f"\n{dose_label} · <b>{rem} left</b> ({after} left after this)"
    note = f"\n<i>{html.escape(dose.instruction)}</i>" if dose.instruction else ""
    text = f"{icon} <b>{html.escape(dose.name)}</b> · {html.escape(dose.dose_text)}{note}{status_line}"

    rows: list[list[InlineKeyboardButton]] = []
    if dose.status in ("pending", "snoozed"):
        dc = _date_code(dose.service_date)
        mc = MED_TO_CODE[dose.med_id]
        si = dose.slot_index
        rows.append([
            InlineKeyboardButton("✅ Taken", callback_data=f"d:t:{dc}:{mc}:{si}"),
            InlineKeyboardButton("⏰ Postpone", callback_data=f"d:p:{dc}:{mc}:{si}"),
            InlineKeyboardButton("⏭ Skip", callback_data=f"d:s:{dc}:{mc}:{si}"),
        ])
    return text, InlineKeyboardMarkup(rows)


def _date_picker_keyboard(today: date) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(f"Today ({today.strftime('%b %d')})", callback_data=f"dt:{today.isoformat()}"),
            InlineKeyboardButton(
                f"Yesterday ({(today - timedelta(days=1)).strftime('%b %d')})",
                callback_data=f"dt:{(today - timedelta(days=1)).isoformat()}",
            ),
        ],
        [
            InlineKeyboardButton(
                f"2 days ago ({(today - timedelta(days=2)).strftime('%b %d')})",
                callback_data=f"dt:{(today - timedelta(days=2)).isoformat()}",
            ),
            InlineKeyboardButton(
                f"3 days ago ({(today - timedelta(days=3)).strftime('%b %d')})",
                callback_data=f"dt:{(today - timedelta(days=3)).isoformat()}",
            ),
        ],
        [InlineKeyboardButton("📅 Pick another date", callback_data=f"cal:{today.strftime('%Y-%m')}")],
    ]
    return InlineKeyboardMarkup(rows)


def _calendar_keyboard(year: int, month: int) -> InlineKeyboardMarkup:
    cal = calendar.Calendar(firstweekday=0)
    month_label = f"{calendar.month_name[month]} {year}"
    prev_m = date(year, month, 1) - timedelta(days=1)
    next_m = date(year, month, 28) + timedelta(days=10)
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton("‹", callback_data=f"cal:{prev_m.strftime('%Y-%m')}"),
            InlineKeyboardButton(month_label, callback_data="noop"),
            InlineKeyboardButton("›", callback_data=f"cal:{next_m.strftime('%Y-%m')}"),
        ],
        [InlineKeyboardButton(d, callback_data="noop") for d in ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")],
    ]
    for week in cal.monthdayscalendar(year, month):
        row = []
        for day_num in week:
            if day_num == 0:
                row.append(InlineKeyboardButton(" ", callback_data="noop"))
            else:
                iso = f"{year:04d}-{month:02d}-{day_num:02d}"
                row.append(InlineKeyboardButton(str(day_num), callback_data=f"dt:{iso}"))
        rows.append(row)
    return InlineKeyboardMarkup(rows)


def _shift_confirm_keyboard(
    service_date: str, shift_min: int, span_min: int
) -> tuple[str, InlineKeyboardMarkup]:
    dc = _date_code(service_date)
    end_str = format_min(shift_min + span_min)
    start_str = format_min(shift_min, include_next_day=False)
    lines = [
        f"🌅 First dose logged near <b>{start_str}</b>.",
        f"Shift today's 12h window to <b>{start_str}–{end_str}</b>?",
    ]
    rows = [[
        InlineKeyboardButton(f"✅ Shift to {start_str}–{end_str}", callback_data=f"sh:y:{dc}:{shift_min}"),
        InlineKeyboardButton("Keep default", callback_data=f"sh:n:{dc}"),
    ]]
    if shift_min + span_min > MIDNIGHT_MIN:
        c_span = compressed_span_for_start(shift_min)
        c_end = format_min(shift_min + c_span, include_next_day=False)
        lines.append(f"<i>Heads-up: {end_str} crosses midnight. You can compress before midnight instead.</i>")
        rows.append([
            InlineKeyboardButton(f"🌙 Compress {start_str}–{c_end}", callback_data=f"sh:c:{dc}:{shift_min}"),
        ])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def _today_summary_message(
    schedule: DailySchedule, webapp_url: str, *, tz_name: str = "Asia/Kolkata", now_min: int | None = None
) -> tuple[str, InlineKeyboardMarkup]:
    a = schedule.anchor
    local_now = now_local(tz_name)
    cur_min = (local_now.hour * 60 + local_now.minute) if now_min is None else now_min
    tz_label = tz_short_label(tz_name, local_now)
    day_label = f"Day {schedule.recovery_day}" if schedule.recovery_day >= 1 else f"Pre-op (starts {schedule.service_date})"
    lines = [
        f"<b>Today · {day_label}</b> ({format_min(cur_min, include_next_day=False)} {tz_label})",
        f"🕘 Window: <b>{format_min(a.start_min, include_next_day=False)}–{format_min(a.end_min)}</b>"
        + (f" <i>({a.source})</i>" if a.source != "default" else ""),
        f"📊 Progress: <b>{schedule.taken_today}/{schedule.total_today}</b> done"
        + (f" · {schedule.skipped_today} skipped" if schedule.skipped_today else ""),
    ]
    if schedule.midnight_warning:
        lines.append("<i>⚠ Window runs past midnight — tap Compress in /wake if sleeping earlier.</i>")

    focus, focus_kind, earlier = pick_current_drop_session(schedule.drop_sessions, cur_min)
    if focus:
        names = " → ".join(i.short_name for i in focus.items if i.status in ("pending", "snoozed"))
        lines.append("")
        if focus_kind == "due_now":
            lines.append(f"💧 <b>Due now ({focus.nominal_time} {tz_label}):</b>\n   {html.escape(names)}")
        elif focus_kind == "upcoming":
            delta = focus.nominal_min - cur_min
            eta = f"in {delta // 60}h {delta % 60}m" if delta >= 60 else f"in {delta}m"
            lines.append(f"💧 <b>Up next ({focus.nominal_time} {tz_label} · {eta}):</b>\n   {html.escape(names)}")
        else:
            lines.append(f"💧 <b>Latest unlogged ({focus.nominal_time} {tz_label}):</b>\n   {html.escape(names)}")
    elif schedule.drop_sessions:
        lines.append("\n💧 All drop sessions done today!")

    if earlier:
        span_note = f"{earlier[0].nominal_time}–{earlier[-1].nominal_time}" if len(earlier) > 1 else earlier[0].nominal_time
        lines.append(f"<i>Earlier today: {len(earlier)} unlogged ({span_note}) — check off in Mini App if taken.</i>")

    active_oral = [s for s in schedule.summaries if s.kind != "drop" and not s.completed_course]
    if active_oral:
        lines.append("")
        lines.append("💊 <b>Tablets remaining:</b>")
        for s in active_oral:
            unit = "caps" if s.kind == "capsule" else "tabs"
            lines.append(f"• {html.escape(s.short_name)}: <b>{s.remaining}</b>/{s.total_doses} {unit} left")

    rows: list[list[InlineKeyboardButton]] = []
    wa = _webapp_button(webapp_url, "📱 Open Hana Drops")
    if wa:
        rows.append([wa])
    rows.append([
        InlineKeyboardButton("🌅 Shift Wake", callback_data=f"wk:{_date_code(schedule.service_date)}"),
        InlineKeyboardButton("💊 Tablets", callback_data="nav:tablets"),
        InlineKeyboardButton("🗓 Course", callback_data="nav:course"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def _tablets_text(storage: Storage, user: dict[str, Any], target_date: str) -> str:
    summaries = compute_summaries(
        user["surgery_date"],
        target_date,
        storage.get_overrides(int(user["user_id"])),
        storage.get_cumulative_counts(int(user["user_id"])),
        cyclosporine_brand=str(user.get("cyclosporine_brand") or "cequa"),
    )
    lines = ["💊 <b>Tablets &amp; Capsules Remaining</b>", ""]
    for s in summaries:
        if s.kind == "drop":
            continue
        unit = "cap" if s.kind == "capsule" else "tab"
        unit_p = f"{unit}s"
        status = "Done" if s.completed_course else s.phase_label
        skip_note = f" · {s.skipped_logged} skipped" if s.skipped_logged else ""
        lines.append(
            f"• <b>{html.escape(s.name)}</b> — <b>{s.remaining}</b>/{s.total_doses} {unit_p} left{skip_note}\n"
            f"  <i>{html.escape(status)} · ends {s.end_date}</i>"
        )
        if s.safety_note:
            lines.append(f"  <i>⚠ {html.escape(s.safety_note)}</i>")
    return "\n".join(lines)


def _course_text(storage: Storage, user: dict[str, Any], target_date: str) -> str:
    summaries = compute_summaries(
        user["surgery_date"],
        target_date,
        storage.get_overrides(int(user["user_id"])),
        storage.get_cumulative_counts(int(user["user_id"])),
        cyclosporine_brand=str(user.get("cyclosporine_brand") or "cequa"),
    )
    day = recovery_day(user["surgery_date"], target_date)
    lines = [
        f"🗓 <b>Recovery Roadmap · Day {day}</b>",
        f"<i>Surgery date: {user['surgery_date']} (Day 1)</i>",
        "",
    ]
    for s in summaries:
        icon = "💧" if s.kind == "drop" else "💊"
        if s.paused:
            badge = "⏸ Paused"
        elif s.completed_course:
            badge = "✅ Finished"
        else:
            badge = f"{s.days_left}d left"
        extra = ""
        if s.total_doses is not None:
            extra = f" · <b>{s.remaining}</b> left"
        lines.append(
            f"{icon} <b>{html.escape(s.short_name)}</b> ({badge}{extra})\n"
            f"   {html.escape(s.phase_label)} · ends {s.end_date}"
        )
    return "\n".join(lines)


def _settings_view(user: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    start_s = format_min(int(user["default_start_min"]), include_next_day=False)
    end_s = format_min(int(user["default_start_min"]) + int(user["span_min"]))
    gap = int(user["drop_gap_min"])
    hold_s = int(user.get("drop_hold_sec", 7))
    eye_m = int(user.get("eye_close_min", 3))
    pings = "ON" if user["step_gap_pings"] else "OFF"
    paused = "PAUSED" if user["paused"] else "Active"
    text = (
        "⚙️ <b>Hana Drops Settings</b>\n\n"
        f"• Surgery date: <b>{user['surgery_date']}</b>\n"
        f"• Default window: <b>{start_s}–{end_s}</b> (12h)\n"
        f"• Timezone: <b>{html.escape(user['tz'])}</b>\n"
        f"• Apply hold buffer: <b>{hold_s}s</b>\n"
        f"• Eyes closed timer: <b>{eye_m} min</b>\n"
        f"• Next-drop gap: <b>{gap} min</b>\n"
        f"• Follow-up pings: <b>{pings}</b>\n"
        f"• Reminders: <b>{paused}</b>\n\n"
        "<i>Use the Mini App to adjust hold seconds, eyes-closed minutes, durations, tablet counts, theme, and text size.</i>"
    )
    rows = [
        [
            InlineKeyboardButton(f"Eyes: 2m{' ✓' if eye_m == 2 else ''}", callback_data="set:eye:2"),
            InlineKeyboardButton(f"Eyes: 3m{' ✓' if eye_m == 3 else ''}", callback_data="set:eye:3"),
            InlineKeyboardButton(f"Eyes: 5m{' ✓' if eye_m == 5 else ''}", callback_data="set:eye:5"),
        ],
        [
            InlineKeyboardButton(f"Gap: 3m{' ✓' if gap == 3 else ''}", callback_data="set:gap:3"),
            InlineKeyboardButton(f"Gap: 5m{' ✓' if gap == 5 else ''}", callback_data="set:gap:5"),
            InlineKeyboardButton(f"Gap: 10m{' ✓' if gap == 10 else ''}", callback_data="set:gap:10"),
        ],
        [
            InlineKeyboardButton(
                f"Follow-up pings: {pings}",
                callback_data=f"set:pings:{0 if user['step_gap_pings'] else 1}",
            ),
            InlineKeyboardButton(
                "▶ Resume" if user["paused"] else "⏸ Pause All",
                callback_data=f"set:pause:{0 if user['paused'] else 1}",
            ),
        ],
        [InlineKeyboardButton("📅 Change Surgery Date", callback_data="nav:resurgery")],
    ]
    return text, InlineKeyboardMarkup(rows)


def _require_onboarded(storage: Storage, update: Update) -> dict[str, Any] | None:
    tg_user = update.effective_user
    if not tg_user:
        return None
    user = storage.upsert_user(tg_user.id, first_name=tg_user.first_name or "", username=tg_user.username or "")
    if not user.get("surgery_date") or user.get("onboarding_step") != "done":
        return None
    return user


def _earlier_today_prompt(user: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    local_now = now_local(user["tz"])
    tz_label = tz_short_label(user["tz"], local_now)
    now_str = format_min(local_now.hour * 60 + local_now.minute, include_next_day=False)
    text = (
        f"💧 <b>Earlier today (before {now_str} {tz_label}):</b>\n"
        "Have you already used your drops &amp; tablets from morning up to now?\n\n"
        "<i>I won't mark past slots as missed — I'll start reminding you from now forward.</i>"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Yes, already taken (Recommended)", callback_data="ed:y")],
        [InlineKeyboardButton("Skip past — fresh start from now", callback_data="ed:n")],
    ])
    return text, kb


def _resolve_earlier_today(storage: Storage, user: dict[str, Any], *, mark_taken: bool) -> int:
    uid = int(user["user_id"])
    local_now = now_local(user["tz"])
    today_iso = local_now.date().isoformat()
    cutoff_min = local_now.hour * 60 + local_now.minute - 15
    schedule = _build_schedule_for_date(storage, user, today_iso)
    now_ts = int(time.time())
    count = 0

    for sess in schedule.drop_sessions:
        if sess.nominal_min < cutoff_min:
            storage.mark_notified(uid, today_iso, f"session:{sess.session_key}")
            for item in sess.items:
                if item.status == "pending":
                    if mark_taken:
                        storage.log_dose(uid, today_iso, item.med_id, item.slot_index, item.nominal_min, "taken", actual_ts=now_ts, record_undo=False)
                    count += 1

    for tab in schedule.tablet_events:
        if tab.nominal_min < cutoff_min:
            storage.mark_notified(uid, today_iso, f"tablet:{tab.med_id}:{tab.slot_index}:{tab.nominal_min}")
            if tab.status == "pending":
                if mark_taken:
                    storage.log_dose(uid, today_iso, tab.med_id, tab.slot_index, tab.nominal_min, "taken", actual_ts=now_ts, record_undo=False)
                count += 1
    return count


def _apply_surgery_date(
    storage: Storage, user: dict[str, Any], iso_date: str, webapp_url: str = ""
) -> tuple[str, InlineKeyboardMarkup]:
    uid = int(user["user_id"])
    local_now = now_local(user["tz"])
    today = local_now.date()
    day = recovery_day(iso_date, today)
    user = storage.update_user(uid, surgery_date=iso_date, onboarding_step="done") or user

    if day > 1:
        text = (
            f"✅ Surgery date set to <b>{iso_date}</b> (Today is <b>Day {day}</b>).\n\n"
            "Since you are already mid-course, how should we initialize your tablet counts?"
        )
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("Assume earlier days taken", callback_data="mc:est")],
            [InlineKeyboardButton("Start all counts fresh (0 taken)", callback_data="mc:zero")],
        ])
        return text, kb

    now_min = local_now.hour * 60 + local_now.minute
    if now_min > int(user["default_start_min"]) + 30:
        return _earlier_today_prompt(user)

    schedule = _build_schedule_for_date(storage, user, today.isoformat())
    summary_text, summary_kb = _today_summary_message(schedule, webapp_url, tz_name=user["tz"])
    return (
        f"✅ Surgery date set to <b>{iso_date}</b> (<b>Day {day}</b>).\n\n"
        f"{summary_text}"
    ), summary_kb


def build_application(config: Config, storage: Storage) -> Application:
    app = Application.builder().token(config.bot_token).build()
    app.bot_data["config"] = config
    app.bot_data["storage"] = storage

    async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        tg_user = update.effective_user
        msg = update.effective_message
        if not tg_user or not msg:
            return
        user = storage.upsert_user(
            tg_user.id,
            first_name=tg_user.first_name or "",
            username=tg_user.username or "",
            default_tz=config.default_tz,
        )
        if user.get("surgery_date") and user.get("onboarding_step") == "done":
            today_iso = now_local(user["tz"]).date().isoformat()
            schedule = _build_schedule_for_date(storage, user, today_iso)
            text, kb = _today_summary_message(schedule, config.webapp_url, tz_name=user["tz"])
            await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
            return

        # New user: always show the Ground Truth course IMMEDIATELY before asking surgery date.
        await msg.reply_text(
            "👋 <b>Welcome to Hana Drops</b>\n"
            "Calm, eye-comfort reminders for your ASA / PRK recovery.\n\n"
            + format_ground_truth_overview(),
            parse_mode=ParseMode.HTML,
        )
        today = now_local(user["tz"]).date()
        storage.update_user(tg_user.id, onboarding_step="surgery_date")
        await msg.reply_text(
            "📅 <b>When was your surgery date?</b> (counted as Day 1)\n"
            "<i>Tap a button below or reply with YYYY-MM-DD (e.g. 2026-12-21).</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=_date_picker_keyboard(today),
        )

    async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg:
            return
        user = _require_onboarded(storage, update)
        if not user:
            await cmd_start(update, context)
            return
        today_iso = now_local(user["tz"]).date().isoformat()
        schedule = _build_schedule_for_date(storage, user, today_iso)
        text, kb = _today_summary_message(schedule, config.webapp_url, tz_name=user["tz"])
        await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

    async def cmd_wake(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg:
            return
        user = _require_onboarded(storage, update)
        if not user:
            await cmd_start(update, context)
            return
        uid = int(user["user_id"])
        local_now = now_local(user["tz"])
        today_iso = local_now.date().isoformat()
        args = context.args or []

        if not args:
            dc = _date_code(today_iso)
            kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("Now", callback_data=f"sh:y:{dc}:{round_to_5(local_now.hour * 60 + local_now.minute)}"),
                    InlineKeyboardButton("09:00", callback_data=f"sh:y:{dc}:540"),
                    InlineKeyboardButton("10:00", callback_data=f"sh:y:{dc}:600"),
                ],
                [
                    InlineKeyboardButton("10:30", callback_data=f"sh:y:{dc}:630"),
                    InlineKeyboardButton("11:00", callback_data=f"sh:y:{dc}:660"),
                    InlineKeyboardButton("12:00", callback_data=f"sh:y:{dc}:720"),
                ],
                [InlineKeyboardButton("Reset to default", callback_data=f"sh:n:{dc}")],
            ])
            await msg.reply_text(
                "🌅 <b>Set today's wake / first-drop time</b>\n"
                "All remaining drops space equally across 12 hours (resets tomorrow).\n"
                "<i>Or type:</i> <code>/wake 10:30</code> · <code>/wake now</code> · <code>/wake reset</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
            return

        arg = args[0].strip().lower()
        if arg == "reset":
            storage.clear_anchor(uid, today_iso)
            await msg.reply_text("↩ Today's window reset to your default schedule.")
            return
        try:
            start_min = (
                round_to_5(local_now.hour * 60 + local_now.minute)
                if arg == "now"
                else parse_hhmm(arg)
            )
        except ValueError:
            await msg.reply_text("Use <code>/wake 10:30</code>, <code>/wake now</code>, or <code>/wake reset</code>.", parse_mode=ParseMode.HTML)
            return

        span_min = int(user["span_min"])
        storage.set_anchor(uid, today_iso, start_min, span_min, source="manual")
        end_str = format_min(start_min + span_min)
        text = f"🌅 Today's 12h window set to <b>{format_min(start_min, include_next_day=False)}–{end_str}</b>."
        kb = None
        if start_min + span_min > MIDNIGHT_MIN:
            dc = _date_code(today_iso)
            c_span = compressed_span_for_start(start_min)
            c_end = format_min(start_min + c_span, include_next_day=False)
            text += f"\n<i>Crosses midnight — tap below to finish before midnight instead.</i>"
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton(f"🌙 Compress to {format_min(start_min, include_next_day=False)}–{c_end}", callback_data=f"sh:c:{dc}:{start_min}")
            ]])
        await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

    async def cmd_tablets(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg:
            return
        user = _require_onboarded(storage, update)
        if not user:
            await cmd_start(update, context)
            return
        today_iso = now_local(user["tz"]).date().isoformat()
        await msg.reply_text(_tablets_text(storage, user, today_iso), parse_mode=ParseMode.HTML)

    async def cmd_course(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg:
            return
        user = _require_onboarded(storage, update)
        if not user:
            await cmd_start(update, context)
            return
        today_iso = now_local(user["tz"]).date().isoformat()
        await msg.reply_text(_course_text(storage, user, today_iso), parse_mode=ParseMode.HTML)

    async def cmd_care(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg:
            return
        lines = [format_ground_truth_overview(), "", "📋 <b>All Post-Op Expectations</b>"]
        for i, g in enumerate(POST_OP_GUIDANCE, 1):
            lines.append(f"{i}. {html.escape(g)}")
        await msg.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

    async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg:
            return
        user = _require_onboarded(storage, update)
        if not user:
            await cmd_start(update, context)
            return
        text, kb = _settings_view(user)
        wa = _webapp_button(config.webapp_url, "📱 Full Settings in Mini App")
        if wa:
            kb = InlineKeyboardMarkup([*kb.inline_keyboard, [wa]])
        await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

    async def cmd_undo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        tg_user = update.effective_user
        if not msg or not tg_user:
            return
        user = storage.get_user(tg_user.id)
        if user and user.get("surgery_date"):
            today_iso = now_local(user["tz"]).date().isoformat()
            sched = _build_schedule_for_date(storage, user, today_iso)
            dc = _date_code(today_iso)
            done_items = [
                (i.actual_ts or 0, s.nominal_time, i)
                for s in sched.drop_sessions
                for i in s.items
                if i.status in ("taken", "skipped")
            ] + [
                (t.actual_ts or 0, t.nominal_time, t)
                for t in sched.tablet_events
                if t.status in ("taken", "skipped")
            ]
            done_items.sort(key=lambda x: x[0], reverse=True)
            if done_items:
                rows = [
                    [InlineKeyboardButton(
                        f"↩ Undo {item.short_name} ({tlabel})",
                        callback_data=f"d:u:{dc}:{MED_TO_CODE[item.med_id]}:{item.slot_index}",
                    )]
                    for _, tlabel, item in done_items[:10]
                ]
                rows.append([InlineKeyboardButton("↩ Undo last action (incl. wake shift)", callback_data="undo:last")])
                await msg.reply_text(
                    "↩ <b>Tap any dose to undo it:</b>\n<i>Showing today's most recent logged doses.</i>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup(rows),
                )
                return

        res = storage.undo_last(tg_user.id)
        if not res:
            await msg.reply_text("Nothing to undo.")
            return
        await msg.reply_text(f"↩ Undid last <b>{res['action_type']}</b> update.", parse_mode=ParseMode.HTML)

    async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        tg_user = update.effective_user
        if not msg or not tg_user:
            return
        storage.update_user(tg_user.id, paused=1)
        await msg.reply_text("⏸ Reminders paused. Send /resume anytime to continue.")

    async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        tg_user = update.effective_user
        if not msg or not tg_user:
            return
        storage.update_user(tg_user.id, paused=0)
        await msg.reply_text("▶ Reminders resumed!")

    async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        if not msg:
            return
        await msg.reply_text(
            "<b>Hana Drops Commands</b>\n"
            "/today — Today's schedule & next drop\n"
            "/wake — Shift today's 12h window\n"
            "/tablets — Remaining tablet/capsule counts\n"
            "/course — Full Day 1 → Month 6 roadmap\n"
            "/care — Ground truth sheet & precautions\n"
            "/settings — Gap timer, follow-up pings, pause\n"
            "/undo — Undo last dose or wake shift\n"
            "/pause · /resume — Pause or resume pings",
            parse_mode=ParseMode.HTML,
        )

    async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        msg = update.effective_message
        tg_user = update.effective_user
        if not msg or not tg_user or not msg.text:
            return
        user = storage.get_user(tg_user.id)
        if not user:
            return

        # Handle custom postpone minutes reply when user tapped "Custom"
        pending = context.user_data.get("pending_snooze")
        if pending:
            mins = _parse_minutes_input(msg.text)
            if mins is None:
                await msg.reply_text(
                    "Please reply with minutes between <b>1</b> and <b>240</b> (e.g. <code>20</code>, <code>45m</code>, or <code>1h</code>).",
                    parse_mode=ParseMode.HTML,
                )
                return
            context.user_data.pop("pending_snooze", None)
            now_ts = int(time.time())
            svc_date = pending["service_date"]
            med_id = pending["med_id"]
            slot_idx = int(pending["slot_index"])
            scheduled_min = int(pending["scheduled_min"])
            storage.log_dose(
                tg_user.id, svc_date, med_id, slot_idx, scheduled_min, "snoozed",
                actual_ts=now_ts, snooze_until_ts=now_ts + mins * 60,
            )
            local_target = now_local(user["tz"]) + timedelta(minutes=mins)
            tz_label = tz_short_label(user["tz"], local_target)
            spec = MED_BY_ID[med_id]
            await msg.reply_text(
                f"⏰ Postponed <b>{html.escape(spec.short_name)}</b> by <b>{mins} min</b> "
                f"(will remind at <b>{local_target.strftime('%H:%M')} {tz_label}</b>).",
                parse_mode=ParseMode.HTML,
            )
            return

        if user.get("onboarding_step") != "surgery_date":
            return
        raw = msg.text.strip()
        parsed: date | None = None
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
            try:
                from datetime import datetime
                parsed = datetime.strptime(raw, fmt).date()
                break
            except ValueError:
                continue
        if not parsed:
            await msg.reply_text("Please send your surgery date as <code>YYYY-MM-DD</code> (e.g. <code>2026-12-21</code>) or tap a button above.", parse_mode=ParseMode.HTML)
            return
        text, kb = _apply_surgery_date(storage, user, parsed.isoformat(), config.webapp_url)
        await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

    async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        tg_user = update.effective_user
        if not q or not tg_user or not q.data:
            return
        data = q.data
        if data == "noop":
            await q.answer()
            return

        user = storage.upsert_user(
            tg_user.id, first_name=tg_user.first_name or "", username=tg_user.username or "", default_tz=config.default_tz
        )
        uid = int(user["user_id"])

        try:
            # Calendar navigation
            if data.startswith("cal:"):
                ym = data.split(":", 1)[1]
                yr, mo = (int(x) for x in ym.split("-"))
                await q.answer()
                await q.edit_message_text(
                    "📅 <b>Pick your surgery date:</b>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=_calendar_keyboard(yr, mo),
                )
                return

            # Surgery date selection
            if data.startswith("dt:"):
                iso = data.split(":", 1)[1]
                await q.answer(f"Saved {iso}")
                text, kb = _apply_surgery_date(storage, user, iso, config.webapp_url)
                await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
                return

            # Mid-course tablet offset preset
            if data.startswith("mc:"):
                mode = data.split(":", 1)[1]
                local_now = now_local(user["tz"])
                today_iso = local_now.date().isoformat()
                day = recovery_day(user["surgery_date"], today_iso)
                overrides = storage.get_overrides(uid)
                for spec in MEDICATIONS:
                    if spec.kind == "drop":
                        continue
                    dur = int((overrides.get(spec.med_id) or {}).get("duration_days") or spec.default_duration_days)
                    offset = scheduled_oral_doses_before_day(spec, day, dur) if mode == "est" else 0
                    storage.set_med_override(uid, spec.med_id, taken_offset=offset)
                # Ask about earlier doses today if onboarding mid-day!
                now_min = local_now.hour * 60 + local_now.minute
                if now_min > int(user["default_start_min"]) + 30:
                    e_text, e_kb = _earlier_today_prompt(user)
                    await q.answer("Counts saved!")
                    await q.edit_message_text(e_text, parse_mode=ParseMode.HTML, reply_markup=e_kb)
                    return
                schedule = _build_schedule_for_date(storage, user, today_iso)
                text, kb = _today_summary_message(schedule, config.webapp_url, tz_name=user["tz"])
                await q.answer("Counts initialized!")
                await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
                return

            # Earlier-today drops/tablets acknowledgment during mid-day onboarding
            if data.startswith("ed:"):
                mark_taken = data.split(":", 1)[1] == "y"
                _resolve_earlier_today(storage, user, mark_taken=mark_taken)
                today_iso = now_local(user["tz"]).date().isoformat()
                schedule = _build_schedule_for_date(storage, user, today_iso)
                text, kb = _today_summary_message(schedule, config.webapp_url, tz_name=user["tz"])
                await q.answer("Earlier doses marked taken!" if mark_taken else "Starting fresh from now!")
                await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
                return

            # Wake shift confirmation / actions
            if data.startswith("wk:"):
                svc_date = _from_date_code(data.split(":", 1)[1])
                local_now = now_local(user["tz"])
                dc = _date_code(svc_date)
                kb = InlineKeyboardMarkup([
                    [
                        InlineKeyboardButton("Now", callback_data=f"sh:y:{dc}:{round_to_5(local_now.hour * 60 + local_now.minute)}"),
                        InlineKeyboardButton("10:00", callback_data=f"sh:y:{dc}:600"),
                        InlineKeyboardButton("10:30", callback_data=f"sh:y:{dc}:630"),
                    ],
                    [
                        InlineKeyboardButton("11:00", callback_data=f"sh:y:{dc}:660"),
                        InlineKeyboardButton("12:00", callback_data=f"sh:y:{dc}:720"),
                        InlineKeyboardButton("Reset 9–9", callback_data=f"sh:n:{dc}"),
                    ],
                ])
                await q.answer()
                await q.edit_message_text(
                    "🌅 <b>Pick today's wake / first-drop time</b> (12h span, resets tomorrow):",
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                )
                return

            if data.startswith("sh:"):
                parts = data.split(":")
                action = parts[1]
                svc_date = _from_date_code(parts[2])
                if action == "n":
                    storage.clear_anchor(uid, svc_date)
                    await q.answer("Keeping default window")
                    await q.edit_message_text("👌 Keeping today's default window.")
                    return
                start_min = int(parts[3])
                if action == "c":
                    span_min = compressed_span_for_start(start_min)
                    source = "compressed"
                else:
                    span_min = int(user["span_min"])
                    source = "confirmed"
                storage.set_anchor(uid, svc_date, start_min, span_min, source=source)
                end_s = format_min(start_min + span_min)
                start_s = format_min(start_min, include_next_day=False)
                await q.answer(f"Shifted to {start_s}–{end_s}")
                await q.edit_message_text(
                    f"🌅 Today's window set to <b>{start_s}–{end_s}</b>. Remaining doses updated!",
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("↩ Undo shift", callback_data="undo:last")
                    ]]),
                )
                return

            # Undo button
            if data == "undo:last":
                res = storage.undo_last(uid)
                await q.answer("Undone!" if res else "Nothing to undo")
                if res:
                    await q.edit_message_text(f"↩ Undid last <b>{res['action_type']}</b> update.", parse_mode=ParseMode.HTML)
                return

            # Quick navigation buttons
            if data == "nav:tablets":
                today_iso = now_local(user["tz"]).date().isoformat()
                await q.answer()
                await q.message.reply_text(_tablets_text(storage, user, today_iso), parse_mode=ParseMode.HTML)  # type: ignore[union-attr]
                return
            if data == "nav:course":
                today_iso = now_local(user["tz"]).date().isoformat()
                await q.answer()
                await q.message.reply_text(_course_text(storage, user, today_iso), parse_mode=ParseMode.HTML)  # type: ignore[union-attr]
                return
            if data == "nav:resurgery":
                today = now_local(user["tz"]).date()
                await q.answer()
                await q.edit_message_text(
                    "📅 <b>Choose your actual surgery date:</b>",
                    parse_mode=ParseMode.HTML,
                    reply_markup=_date_picker_keyboard(today),
                )
                return

            # Day 6+ bottle switch: Cequa -> Cizia (room temp) or back
            if data.startswith("sw:"):
                parts = data.split(":")
                brand = parts[1]
                if brand in ("cequa", "cizia"):
                    user = storage.update_user(uid, cyclosporine_brand=brand) or user
                    label = "Cizia Eye Drops (room temp, no fridge)" if brand == "cizia" else "Cequa E/D (keep refrigerated)"
                    await q.answer(f"Switched to {brand.title()}!")
                    await q.edit_message_text(
                        f"🔄 Switched your 2×/day cyclosporine reminder to <b>{html.escape(label)}</b>.\n"
                        "<i>All past logs and your 4-month timeline stay intact.</i>",
                        parse_mode=ParseMode.HTML,
                        reply_markup=InlineKeyboardMarkup([[
                            InlineKeyboardButton("Switch back", callback_data=f"sw:{'cequa' if brand == 'cizia' else 'cizia'}:0"),
                        ]]),
                    )
                return

            # Day 6+ bottle/tube finished: stop reminders cleanly (resumable in Course/Mini App)
            if data.startswith("fin:"):
                parts = data.split(":")
                mcode = parts[1]
                med_id = CODE_TO_MED.get(mcode)
                if med_id and med_id in MED_BY_ID:
                    spec = MED_BY_ID[med_id]
                    storage.set_med_override(uid, med_id, paused=True, custom_note="finished")
                    await q.answer(f"{spec.short_name} marked finished!")
                    await q.edit_message_text(
                        f"🏁 Marked <b>{html.escape(spec.name)}</b> as <b>finished</b>.\n"
                        "<i>Reminders for it are stopped. You can resume anytime in Course tab (Mini App).</i>",
                        parse_mode=ParseMode.HTML,
                        reply_markup=InlineKeyboardMarkup([[
                            InlineKeyboardButton("↩ Undo / Resume", callback_data=f"res:{mcode}"),
                        ]]),
                    )
                return

            if data.startswith("res:"):
                mcode = data.split(":", 1)[1]
                med_id = CODE_TO_MED.get(mcode)
                if med_id and med_id in MED_BY_ID:
                    spec = MED_BY_ID[med_id]
                    storage.set_med_override(uid, med_id, paused=False, custom_note="")
                    await q.answer(f"{spec.short_name} resumed!")
                    await q.edit_message_text(f"▶ Resumed <b>{html.escape(spec.name)}</b> reminders.", parse_mode=ParseMode.HTML)
                return

            # Quick settings toggles
            if data.startswith("set:"):
                _, key, val = data.split(":")
                if key == "gap":
                    user = storage.update_user(uid, drop_gap_min=int(val)) or user
                elif key == "eye":
                    user = storage.update_user(uid, eye_close_min=int(val)) or user
                elif key == "pings":
                    user = storage.update_user(uid, step_gap_pings=int(val)) or user
                elif key == "pause":
                    user = storage.update_user(uid, paused=int(val)) or user
                text, kb = _settings_view(user)
                await q.answer("Saved")
                await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
                return

            # Dose actions: d:<t|a|u|s|z|p|c|b>:<yymmdd>:<med_code>:<slot_index>[:<minutes>]
            if data.startswith("d:"):
                parts = data.split(":")
                act, dcode, mcode, slot_s = parts[1], parts[2], parts[3], parts[4]
                custom_mins = int(parts[5]) if len(parts) > 5 else 15
                svc_date = _from_date_code(dcode)
                med_id = CODE_TO_MED[mcode]
                slot_idx = int(slot_s)
                spec = MED_BY_ID[med_id]

                was_first_taken_today = storage.count_taken_for_date(uid, svc_date) == 0
                existing_anchor = storage.get_anchor(uid, svc_date)
                hold_sec = int(user.get("drop_hold_sec", 7))
                eye_min = int(user.get("eye_close_min", 3))
                schedule_before = _build_schedule_for_date(storage, user, svc_date)

                scheduled_min = schedule_before.anchor.start_min
                owning_session: DropSession | None = None
                for sess in schedule_before.drop_sessions:
                    for item in sess.items:
                        if item.med_id == med_id and item.slot_index == slot_idx:
                            scheduled_min = item.nominal_min
                            owning_session = sess
                for tab in schedule_before.tablet_events:
                    if tab.med_id == med_id and tab.slot_index == slot_idx:
                        scheduled_min = tab.nominal_min

                # Show postpone duration picker (user chooses exact minutes)
                if act == "p":
                    await q.answer()
                    await q.edit_message_reply_markup(reply_markup=_postpone_picker_keyboard(dcode, mcode, slot_idx))
                    return

                # Back from postpone picker -> restore full original buttons (preserving Day 6+ & Cizia)
                if act == "b":
                    await q.answer()
                    if spec.kind == "drop" and owning_session:
                        _, kb = format_session_card(
                            owning_session,
                            int(user["drop_gap_min"]),
                            recovery_day_num=schedule_before.recovery_day,
                            cyclosporine_brand=str(user.get("cyclosporine_brand") or "cequa"),
                            hold_sec=hold_sec,
                            eye_close_min=eye_min,
                        )
                    else:
                        tab_ev = next((t for t in schedule_before.tablet_events if t.med_id == med_id and t.slot_index == slot_idx), None)
                        summary = next((s for s in schedule_before.summaries if s.med_id == med_id), None)
                        _, kb = format_tablet_card(tab_ev, summary.remaining if summary else None) if tab_ev else ("", InlineKeyboardMarkup([]))
                    await q.edit_message_reply_markup(reply_markup=kb)
                    return

                # Custom postpone duration prompt
                if act == "c":
                    context.user_data["pending_snooze"] = {
                        "service_date": svc_date,
                        "med_id": med_id,
                        "slot_index": slot_idx,
                        "scheduled_min": scheduled_min,
                    }
                    await q.answer()
                    await q.message.reply_text(  # type: ignore[union-attr]
                        f"⏰ How many minutes should I postpone <b>{html.escape(spec.short_name)}</b>?\n"
                        "<i>Reply with a number (e.g. <code>20</code>, <code>45m</code>, or <code>1h</code>).</i>",
                        parse_mode=ParseMode.HTML,
                    )
                    return

                if act == "u":
                    storage.reset_dose(uid, svc_date, med_id, slot_idx)
                    await q.answer(f"↩ Undid {spec.short_name}")
                    rebuilt = _build_schedule_for_date(storage, user, svc_date)
                    if spec.kind == "drop" and owning_session:
                        us = next((s for s in rebuilt.drop_sessions if s.session_key == owning_session.session_key), None)
                        if us:
                            text, kb = format_session_card(
                                us,
                                int(user["drop_gap_min"]),
                                recovery_day_num=rebuilt.recovery_day,
                                cyclosporine_brand=str(user.get("cyclosporine_brand") or "cequa"),
                                hold_sec=hold_sec,
                                eye_close_min=eye_min,
                            )
                            await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
                    else:
                        ut = next((t for t in rebuilt.tablet_events if t.med_id == med_id and t.slot_index == slot_idx), None)
                        sm = next((s for s in rebuilt.summaries if s.med_id == med_id), None)
                        if ut:
                            text, kb = format_tablet_card(ut, sm.remaining if sm else None)
                            await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
                    return

                now_ts = int(time.time())
                if act == "t":
                    storage.log_dose(uid, svc_date, med_id, slot_idx, scheduled_min, "taken", actual_ts=now_ts)
                    await q.answer(f"💧 Hold {hold_sec}s → close eyes {eye_min}m")
                elif act == "a":
                    storage.log_dose(uid, svc_date, med_id, slot_idx, scheduled_min, "taken", actual_ts=now_ts)
                    await q.answer(f"✅ Marked {spec.short_name} already taken")
                elif act == "s":
                    storage.log_dose(uid, svc_date, med_id, slot_idx, scheduled_min, "skipped", actual_ts=now_ts)
                    await q.answer(f"⏭ {spec.short_name} skipped")
                elif act == "z":
                    mins = max(1, min(240, custom_mins))
                    storage.log_dose(
                        uid, svc_date, med_id, slot_idx, scheduled_min, "snoozed",
                        actual_ts=now_ts, snooze_until_ts=now_ts + mins * 60,
                    )
                    local_target = now_local(user["tz"]) + timedelta(minutes=mins)
                    tz_label = tz_short_label(user["tz"], local_target)
                    await q.answer(f"⏰ Postponed {mins} min")
                    await q.edit_message_text(
                        f"⏰ Postponed <b>{html.escape(spec.short_name)}</b> by <b>{mins} min</b> "
                        f"(will remind at <b>{local_target.strftime('%H:%M')} {tz_label}</b>).",
                        parse_mode=ParseMode.HTML,
                        reply_markup=InlineKeyboardMarkup([[
                            InlineKeyboardButton(f"↩ Undo postpone", callback_data=f"d:u:{dcode}:{mcode}:{slot_idx}"),
                        ]]),
                    )
                    return

                schedule_after = _build_schedule_for_date(storage, user, svc_date)
                local_now = now_local(user["tz"])
                now_min = local_now.hour * 60 + local_now.minute
                live_window = (
                    local_now.date().isoformat() == svc_date
                    and is_live_drop_window(scheduled_min, now_min)
                )
                if spec.kind == "drop" and owning_session:
                    updated_sess = next(
                        (s for s in schedule_after.drop_sessions if s.session_key == owning_session.session_key),
                        None,
                    )
                    if updated_sess:
                        next_pending = updated_sess.first_pending
                        gap = int(user["drop_gap_min"])
                        hold_sec = int(user.get("drop_hold_sec", 7))
                        eye_min = int(user.get("eye_close_min", 3))
                        base_ts = now_ts + hold_sec
                        eye_due_ts = base_ts + eye_min * 60
                        next_due_ts: int | None = None
                        if act == "t" and live_window:
                            # Schedule eyes-closed + next-drop pings ONLY for current/live sessions,
                            # never for retroactive logging of morning/afternoon drops!
                            if next_pending and int(user["step_gap_pings"]):
                                next_due_ts = base_ts + gap * 60
                                storage.schedule_gap_ping(
                                    uid, svc_date, updated_sess.session_key,
                                    next_pending.med_id, next_pending.slot_index,
                                    next_due_ts,
                                )
                            storage.schedule_eye_open_ping(
                                uid, svc_date, med_id, slot_idx,
                                hold_until_ts=base_ts,
                                due_ts=eye_due_ts,
                                next_med_id=next_pending.med_id if next_pending else None,
                                next_due_ts=next_due_ts,
                            )
                        elif act == "s":
                            pass
                        text, kb = format_session_card(
                            updated_sess,
                            gap,
                            recovery_day_num=schedule_after.recovery_day,
                            cyclosporine_brand=str(user.get("cyclosporine_brand") or "cequa"),
                            hold_sec=hold_sec,
                            eye_close_min=eye_min,
                        )
                        if act == "t" and live_window:
                            local_open = local_now + timedelta(seconds=hold_sec + eye_min * 60)
                            tz_label = tz_short_label(user["tz"], local_open)
                            text += (
                                f"\n\n😌 <b>Put 1 drop in each eye ({hold_sec}s)</b>, then keep eyes closed for "
                                f"<b>{eye_min} min</b>.\n<i>👀 I'll ping you at <b>{local_open.strftime('%H:%M')} {tz_label}</b> to open your eyes.</i>"
                            )
                            if next_pending and int(user["step_gap_pings"]):
                                text += f"\n<i>⏳ Next drop ({html.escape(next_pending.short_name)}) ping in {gap} min.</i>"
                        elif act == "t" and not live_window:
                            text += (
                                f"\n\n✅ Logged earlier <b>{html.escape(spec.short_name)}</b> ({format_min(scheduled_min)}) — "
                                "<i>no eyes-closed timer started because that session already passed.</i>"
                            )
                        elif act == "a":
                            # Already taken earlier: record silently, no 3-min eyes-closed timer needed.
                            if next_pending and int(user["step_gap_pings"]):
                                text += f"\n\n✅ Marked <b>{html.escape(spec.short_name)}</b> as already taken. Next: <b>{html.escape(next_pending.short_name)}</b>."
                            else:
                                text += f"\n\n✅ Marked <b>{html.escape(spec.short_name)}</b> as already taken."
                        elif act == "s":
                            pass
                        if act in ("t", "a", "s"):
                            kb = InlineKeyboardMarkup([
                                *kb.inline_keyboard,
                                [InlineKeyboardButton(f"↩ Undo {spec.short_name}", callback_data=f"d:u:{dcode}:{mcode}:{slot_idx}")],
                            ])
                        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
                else:
                    updated_tab = next(
                        (t for t in schedule_after.tablet_events if t.med_id == med_id and t.slot_index == slot_idx),
                        None,
                    )
                    summary = next((s for s in schedule_after.summaries if s.med_id == med_id), None)
                    if updated_tab:
                        text, kb = format_tablet_card(updated_tab, summary.remaining if summary else None)
                        if act in ("t", "a", "s"):
                            kb = InlineKeyboardMarkup([
                                *kb.inline_keyboard,
                                [InlineKeyboardButton(f"↩ Undo {spec.short_name}", callback_data=f"d:u:{dcode}:{mcode}:{slot_idx}")],
                            ])
                        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

                # Ask confirmation BEFORE shifting when first morning dose is logged late (within 6h of default start).
                if act == "t" and was_first_taken_today and existing_anchor is None:
                    default_start = int(user["default_start_min"])
                    if local_now.date().isoformat() == svc_date and (default_start + 20) <= now_min <= (default_start + 360):
                        shift_min = round_to_5(now_min)
                        s_text, s_kb = _shift_confirm_keyboard(svc_date, shift_min, int(user["span_min"]))
                        await q.message.reply_text(s_text, parse_mode=ParseMode.HTML, reply_markup=s_kb)  # type: ignore[union-attr]
                return
        except BadRequest as exc:
            if "Message is not modified" not in str(exc):
                log.warning("Telegram BadRequest on callback %s: %s", data, exc)
            return

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("today", cmd_today))
    app.add_handler(CommandHandler("wake", cmd_wake))
    app.add_handler(CommandHandler("tablets", cmd_tablets))
    app.add_handler(CommandHandler("course", cmd_course))
    app.add_handler(CommandHandler("care", cmd_care))
    app.add_handler(CommandHandler("settings", cmd_settings))
    app.add_handler(CommandHandler("undo", cmd_undo))
    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    return app


async def configure_bot_metadata(app: Application, webapp_url: str) -> None:
    commands = [
        BotCommand("today", "Today's schedule & next drop"),
        BotCommand("wake", "Shift today's 12h wake window"),
        BotCommand("tablets", "Remaining tablet/capsule counts"),
        BotCommand("course", "Full Day 1 -> Month 6 roadmap"),
        BotCommand("care", "Prescription sheet & precautions"),
        BotCommand("settings", "Gap timer, pings & pause"),
        BotCommand("undo", "Undo last dose or shift"),
        BotCommand("help", "Command list"),
    ]
    await app.bot.set_my_commands(commands)
    if webapp_url.startswith("https://"):
        await app.bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="Hana Drops", web_app=WebAppInfo(url=webapp_url))
        )
        log.info("Configured Telegram Mini App menu button URL: %s", webapp_url)
