"""Pure deterministic scheduling engine for Hana Drops.

All minutes are stored relative to 00:00 of the user's local service_date and may
exceed 1440 (e.g. 22:30 = 1350, next-day 02:00 = 1560) to avoid midnight wrap bugs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from .ground_truth import (
    CARE_MILESTONES,
    DEFAULT_DROP_GAP_MIN,
    DEFAULT_SPAN_MIN,
    DEFAULT_START_MIN,
    DROP_ORDER_NOTE,
    MEDICATIONS,
    MED_BY_ID,
    MEDICAL_DISCLAIMER,
    POST_OP_GUIDANCE,
    CareMilestone,
    MedPhase,
    MedicationSpec,
)

CLUSTER_WINDOW_MIN = 15
MIDNIGHT_MIN = 1440
MIN_COMPRESSED_SPAN_MIN = 180
LATEST_COMPRESSED_END_MIN = 1435  # 23:55


@dataclass(frozen=True)
class AnchorWindow:
    service_date: str
    start_min: int
    span_min: int
    source: str = "default"  # default | confirmed | manual | compressed

    @property
    def end_min(self) -> int:
        return self.start_min + self.span_min

    @property
    def crosses_midnight(self) -> bool:
        return self.end_min > MIDNIGHT_MIN


@dataclass(frozen=True)
class ScheduledDose:
    service_date: str
    med_id: str
    name: str
    short_name: str
    kind: str
    order: int
    slot_index: int
    total_slots_today: int
    nominal_min: int
    guided_min: int
    dose_text: str
    instruction: str
    is_lubricant: bool
    status: str = "pending"        # pending | taken | skipped | snoozed
    actual_ts: int | None = None
    snooze_until_ts: int | None = None
    # Populated for oral tablets/capsules
    dose_number: int | None = None
    total_doses: int | None = None
    remaining_after_done: int | None = None

    @property
    def nominal_time(self) -> str:
        return format_min(self.nominal_min)

    @property
    def guided_time(self) -> str:
        return format_min(self.guided_min)


@dataclass(frozen=True)
class DropSession:
    service_date: str
    session_key: str               # e.g. "0900"
    nominal_min: int
    items: tuple[ScheduledDose, ...]

    @property
    def nominal_time(self) -> str:
        return format_min(self.nominal_min)

    @property
    def all_done(self) -> bool:
        return all(i.status in ("taken", "skipped") for i in self.items)

    @property
    def first_pending(self) -> ScheduledDose | None:
        for item in self.items:
            if item.status in ("pending", "snoozed"):
                return item
        return None


@dataclass(frozen=True)
class MedicationSummary:
    med_id: str
    name: str
    short_name: str
    kind: str
    role: str
    dose_text: str
    printed_regimen: str
    instruction: str
    safety_note: str
    duration_days: int
    duration_choices: tuple[int, ...]
    start_date: str
    end_date: str
    current_day: int
    active_today: bool
    completed_course: bool
    phase_label: str
    times_today: int
    paused: bool
    total_doses: int | None
    taken_offset: int
    taken_logged: int
    skipped_logged: int
    remaining: int | None
    days_left: int
    is_lubricant: bool


@dataclass(frozen=True)
class DailySchedule:
    service_date: str
    recovery_day: int
    anchor: AnchorWindow
    drop_sessions: tuple[DropSession, ...]
    tablet_events: tuple[ScheduledDose, ...]
    care_milestones: tuple[CareMilestone, ...]
    summaries: tuple[MedicationSummary, ...]
    taken_today: int
    skipped_today: int
    total_today: int
    midnight_warning: bool


def round_to_5(minutes: float) -> int:
    return int(round(minutes / 5.0) * 5)


def parse_hhmm(value: str) -> int:
    """Parse 'HH:MM' into minutes since 00:00."""
    raw = value.strip()
    parts = raw.split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid time format: {value!r}")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"Time out of range: {value!r}")
    return h * 60 + m


def format_min(minutes: int, *, include_next_day: bool = True) -> str:
    day_offset = minutes // MIDNIGHT_MIN
    mod = minutes % MIDNIGHT_MIN
    h, m = divmod(mod, 60)
    base = f"{h:02d}:{m:02d}"
    if include_next_day and day_offset > 0:
        return f"{base} (+{day_offset}d)"
    return base


def classify_slot_time(nominal_min: int, now_min: int, *, grace_min: int = 30, ahead_min: int = 15) -> str:
    """Classify a dose time relative to user's current local clock.

    Returns 'due_now', 'upcoming', or 'earlier'.
    """
    if (now_min - grace_min) <= nominal_min <= (now_min + ahead_min):
        return "due_now"
    if nominal_min > (now_min + ahead_min):
        return "upcoming"
    return "earlier"


def pick_current_drop_session(
    sessions: tuple[DropSession, ...],
    now_min: int,
    *,
    grace_min: int = 30,
) -> tuple[DropSession | None, str, list[DropSession]]:
    """Return (focus_session, status_label, earlier_unlogged_sessions).

    Prioritizes a session due right now, then the next upcoming session today.
    Never jumps back to morning 09:00 while current/upcoming doses remain.
    """
    pending = [s for s in sessions if not s.all_done]
    due_now = [s for s in pending if classify_slot_time(s.nominal_min, now_min, grace_min=grace_min) == "due_now"]
    upcoming = [s for s in pending if classify_slot_time(s.nominal_min, now_min, grace_min=grace_min) == "upcoming"]
    earlier = [s for s in pending if classify_slot_time(s.nominal_min, now_min, grace_min=grace_min) == "earlier"]
    if due_now:
        return due_now[0], "due_now", earlier
    if upcoming:
        return upcoming[0], "upcoming", earlier
    if earlier:
        return earlier[-1], "earlier", earlier[:-1]
    return None, "done", []


def tz_short_label(tz_name: str, now_dt: datetime | None = None) -> str:
    if tz_name == "Asia/Kolkata":
        return "IST"
    dt = now_dt or now_local(tz_name)
    return dt.tzname() or tz_name


def compressed_span_for_start(start_min: int) -> int:
    """Compress window to end at 23:55 when start_min + 12h crosses midnight."""
    span = LATEST_COMPRESSED_END_MIN - start_min
    return max(MIN_COMPRESSED_SPAN_MIN, span)


def recovery_day(surgery_date: str | date, target_date: str | date) -> int:
    """Surgery Day = Day 1."""
    s = date.fromisoformat(surgery_date) if isinstance(surgery_date, str) else surgery_date
    t = date.fromisoformat(target_date) if isinstance(target_date, str) else target_date
    return (t - s).days + 1


def effective_duration(spec: MedicationSpec, override: dict[str, Any] | None) -> int:
    if override and override.get("duration_days") is not None:
        dur = int(override["duration_days"])
        return max(1, dur)
    return spec.default_duration_days


def active_phase(spec: MedicationSpec, day: int, duration_days: int) -> MedPhase | None:
    if day < 1 or day > duration_days:
        return None
    for phase in spec.phases:
        end = duration_days if phase.end_day is None else min(phase.end_day, duration_days)
        if phase.start_day <= day <= end:
            if phase.weekly_step_days:
                if (day - phase.start_day) % phase.weekly_step_days == 0:
                    return phase
                return None
            return phase
    return None


def compute_slots(
    start_min: int,
    span_min: int,
    phase: MedPhase,
    preferred_start_min: int | None = None,
) -> list[int]:
    """Return equally spaced minute marks inside [start_min, start_min + span_min]."""
    end_min = start_min + span_min
    if phase.hourly:
        slots = []
        cur = start_min
        while cur <= end_min:
            slots.append(cur)
            cur += 60
        return slots or [start_min]
    if phase.weekly_step_days:
        return [preferred_start_min if preferred_start_min is not None else start_min]
    n = phase.times_per_day or 1
    if n <= 1:
        return [preferred_start_min if preferred_start_min is not None else start_min]
    step = span_min / (n - 1)
    return [round_to_5(start_min + i * step) for i in range(n)]


def daily_dose_count(spec: MedicationSpec, day: int, duration_days: int, span_min: int = DEFAULT_SPAN_MIN) -> int:
    phase = active_phase(spec, day, duration_days)
    if phase is None:
        return 0
    if phase.hourly:
        return len(compute_slots(0, span_min, phase))
    if phase.weekly_step_days:
        return 1
    return phase.times_per_day or 1


def total_prescribed_doses(spec: MedicationSpec, duration_days: int) -> int | None:
    """Return exact total dose count for oral tablets/capsules (None for drops)."""
    if spec.kind == "drop":
        return None
    return sum(daily_dose_count(spec, d, duration_days) for d in range(1, duration_days + 1))


def scheduled_oral_doses_before_day(spec: MedicationSpec, day: int, duration_days: int) -> int:
    if spec.kind == "drop" or day <= 1:
        return 0
    return sum(daily_dose_count(spec, d, duration_days) for d in range(1, min(day, duration_days + 1)))


def is_live_drop_window(scheduled_min: int, now_min: int, *, late_grace_min: int = 45) -> bool:
    """Return True if logging this drop now should trigger live hold/eyes-closed/next-drop timers.

    Prevents retroactive check-offs of earlier morning/afternoon sessions from firing
    irrelevant 'open your eyes now!' or follow-up pings hours later.
    """
    return (now_min - scheduled_min) <= late_grace_min


def _cyclosporine_display(spec: MedicationSpec, brand: str) -> tuple[str, str, str]:
    if spec.med_id == "cequa" and brand == "cizia":
        return (
            "Cizia Eye Drops",
            "Cizia",
            "Room-temp Cyclosporine 0.09% (no fridge needed). Wait 5 min before Trehalube.",
        )
    return spec.name, spec.short_name, spec.instruction


def compute_summaries(
    surgery_date: str,
    target_date: str,
    overrides: dict[str, dict[str, Any]],
    cumulative_counts: dict[str, dict[str, int]],
    *,
    cyclosporine_brand: str = "cequa",
) -> list[MedicationSummary]:
    s_date = date.fromisoformat(surgery_date)
    day = recovery_day(s_date, target_date)
    results: list[MedicationSummary] = []

    for spec in MEDICATIONS:
        ov = overrides.get(spec.med_id)
        dur = effective_duration(spec, ov)
        paused = bool(ov and ov.get("paused"))
        taken_offset = int(ov.get("taken_offset", 0)) if ov else 0
        counts = cumulative_counts.get(spec.med_id, {})
        taken_logged = int(counts.get("taken", 0))
        skipped_logged = int(counts.get("skipped", 0))

        end_date = (s_date + timedelta(days=dur - 1)).isoformat()
        phase = active_phase(spec, day, dur)
        # For weekly meds between doses, still mark course active for UI roadmap.
        in_course = 1 <= day <= dur
        if phase is not None:
            phase_label = phase.label
            times_today = 0 if paused else daily_dose_count(spec, day, dur)
            active_today = not paused
        elif in_course and spec.med_id == "biodee_60k":
            next_due = next((d for d in (1, 8, 15, 22) if d > day), None)
            phase_label = f"Weekly — next Day {next_due}" if next_due else "Weekly course complete"
            times_today = 0
            active_today = False
        elif day < 1:
            phase_label = f"Starts Day 1 ({surgery_date})"
            times_today = 0
            active_today = False
        else:
            phase_label = "Completed"
            times_today = 0
            active_today = False

        total_doses = total_prescribed_doses(spec, dur)
        remaining: int | None = None
        if total_doses is not None:
            remaining = max(0, total_doses - taken_offset - taken_logged)

        days_left = max(0, dur - day + 1) if day >= 1 else dur
        if day > dur:
            days_left = 0

        disp_name, disp_short, disp_instr = _cyclosporine_display(spec, cyclosporine_brand)

        results.append(
            MedicationSummary(
                med_id=spec.med_id,
                name=disp_name,
                short_name=disp_short,
                kind=spec.kind,
                role=spec.role,
                dose_text=spec.dose_text,
                printed_regimen=spec.printed_regimen,
                instruction=disp_instr,
                safety_note=spec.safety_note,
                duration_days=dur,
                duration_choices=spec.duration_choices,
                start_date=surgery_date,
                end_date=end_date,
                current_day=day,
                active_today=active_today,
                completed_course=day > dur,
                phase_label=phase_label,
                times_today=times_today,
                paused=paused,
                total_doses=total_doses,
                taken_offset=taken_offset,
                taken_logged=taken_logged,
                skipped_logged=skipped_logged,
                remaining=remaining,
                days_left=days_left,
                is_lubricant=spec.is_lubricant,
            )
        )
    return results


def _cluster_drops(
    events: list[ScheduledDose],
    drop_gap_min: int,
    service_date: str,
) -> tuple[DropSession, ...]:
    if not events:
        return ()
    events_sorted = sorted(events, key=lambda e: (e.nominal_min, e.order))
    groups: list[list[ScheduledDose]] = []
    for ev in events_sorted:
        if groups and (ev.nominal_min - groups[-1][0].nominal_min) <= CLUSTER_WINDOW_MIN:
            groups[-1].append(ev)
        else:
            groups.append([ev])

    sessions: list[DropSession] = []
    used_keys: set[str] = set()
    for group in groups:
        # Within a session, enforce clinical order strictly: Trehalube always last.
        ordered = sorted(group, key=lambda e: (e.order, e.slot_index))
        base_min = ordered[0].nominal_min
        base_key = format_min(base_min, include_next_day=False).replace(":", "")
        key = base_key
        suffix = 2
        while key in used_keys:
            key = f"{base_key}_{suffix}"
            suffix += 1
        used_keys.add(key)

        guided_items = tuple(
            ScheduledDose(
                service_date=ev.service_date,
                med_id=ev.med_id,
                name=ev.name,
                short_name=ev.short_name,
                kind=ev.kind,
                order=ev.order,
                slot_index=ev.slot_index,
                total_slots_today=ev.total_slots_today,
                nominal_min=ev.nominal_min,
                guided_min=base_min + idx * drop_gap_min,
                dose_text=ev.dose_text,
                instruction=ev.instruction,
                is_lubricant=ev.is_lubricant,
                status=ev.status,
                actual_ts=ev.actual_ts,
                snooze_until_ts=ev.snooze_until_ts,
            )
            for idx, ev in enumerate(ordered)
        )
        sessions.append(
            DropSession(
                service_date=service_date,
                session_key=key,
                nominal_min=base_min,
                items=guided_items,
            )
        )
    return tuple(sessions)


def build_daily_schedule(
    user: dict[str, Any],
    overrides: dict[str, dict[str, Any]],
    anchor_row: dict[str, Any] | None,
    day_logs: dict[tuple[str, int], dict[str, Any]],
    cumulative_counts: dict[str, dict[str, int]],
    target_date: str,
) -> DailySchedule:
    surgery_date = user["surgery_date"]
    day = recovery_day(surgery_date, target_date)

    default_start = int(user.get("default_start_min", DEFAULT_START_MIN))
    default_span = int(user.get("span_min", DEFAULT_SPAN_MIN))
    drop_gap = int(user.get("drop_gap_min", DEFAULT_DROP_GAP_MIN))

    if anchor_row:
        anchor = AnchorWindow(
            service_date=target_date,
            start_min=int(anchor_row["start_min"]),
            span_min=int(anchor_row["span_min"]),
            source=str(anchor_row.get("source", "manual")),
        )
    else:
        anchor = AnchorWindow(
            service_date=target_date,
            start_min=default_start,
            span_min=default_span,
            source="default",
        )

    cyclo_brand = str(user.get("cyclosporine_brand") or "cequa")
    summaries = compute_summaries(
        surgery_date, target_date, overrides, cumulative_counts, cyclosporine_brand=cyclo_brand
    )
    summary_by_id = {s.med_id: s for s in summaries}

    drop_events: list[ScheduledDose] = []
    tablet_events: list[ScheduledDose] = []

    for spec in MEDICATIONS:
        ov = overrides.get(spec.med_id)
        if ov and ov.get("paused"):
            continue
        dur = effective_duration(spec, ov)
        phase = active_phase(spec, day, dur)
        if phase is None:
            continue

        disp_name, disp_short, disp_instr = _cyclosporine_display(spec, cyclo_brand)

        pref = (
            ov.get("preferred_start_min")
            if (ov and ov.get("preferred_start_min") is not None)
            else spec.default_start_min
        )
        slots = compute_slots(anchor.start_min, anchor.span_min, phase, preferred_start_min=pref)
        summary = summary_by_id[spec.med_id]

        # Oral dose numbering inside today's schedule.
        taken_before_today = 0
        if spec.kind != "drop":
            taken_today_so_far = sum(
                1 for idx in range(len(slots))
                if day_logs.get((spec.med_id, idx), {}).get("status") == "taken"
            )
            taken_before_today = summary.taken_offset + max(0, summary.taken_logged - taken_today_so_far)

        running_taken = taken_before_today
        for idx, slot_min in enumerate(slots):
            log = day_logs.get((spec.med_id, idx))
            status = str(log["status"]) if log else "pending"
            actual_ts = int(log["actual_ts"]) if (log and log.get("actual_ts") is not None) else None
            snooze_ts = int(log["snooze_until_ts"]) if (log and log.get("snooze_until_ts") is not None) else None

            if spec.kind == "drop":
                drop_events.append(
                    ScheduledDose(
                        service_date=target_date,
                        med_id=spec.med_id,
                        name=disp_name,
                        short_name=disp_short,
                        kind=spec.kind,
                        order=spec.order,
                        slot_index=idx,
                        total_slots_today=len(slots),
                        nominal_min=slot_min,
                        guided_min=slot_min,
                        dose_text=spec.dose_text,
                        instruction=disp_instr,
                        is_lubricant=spec.is_lubricant,
                        status=status,
                        actual_ts=actual_ts,
                        snooze_until_ts=snooze_ts,
                    )
                )
            else:
                total_d = summary.total_doses or 0
                if status == "taken":
                    running_taken += 1
                    dose_num = min(total_d, running_taken)
                    rem_after = max(0, total_d - running_taken)
                else:
                    pending_ahead = sum(
                        1 for prev in range(idx)
                        if day_logs.get((spec.med_id, prev), {}).get("status") == "pending"
                        or day_logs.get((spec.med_id, prev), {}).get("status") == "snoozed"
                        or (spec.med_id, prev) not in day_logs
                    )
                    dose_num = min(total_d, running_taken + 1 + pending_ahead)
                    rem_after = max(0, total_d - (running_taken + 1 + pending_ahead))

                tablet_events.append(
                    ScheduledDose(
                        service_date=target_date,
                        med_id=spec.med_id,
                        name=spec.name,
                        short_name=spec.short_name,
                        kind=spec.kind,
                        order=spec.order,
                        slot_index=idx,
                        total_slots_today=len(slots),
                        nominal_min=slot_min,
                        guided_min=slot_min,
                        dose_text=spec.dose_text,
                        instruction=spec.instruction,
                        is_lubricant=False,
                        status=status,
                        actual_ts=actual_ts,
                        snooze_until_ts=snooze_ts,
                        dose_number=dose_num,
                        total_doses=total_d,
                        remaining_after_done=rem_after,
                    )
                )

    drop_sessions = _cluster_drops(drop_events, drop_gap, target_date)
    tablet_events_sorted = tuple(sorted(tablet_events, key=lambda e: (e.nominal_min, e.order)))
    care_today = tuple(m for m in CARE_MILESTONES if m.day == day)

    all_events = [*drop_events, *tablet_events]
    taken_today = sum(1 for e in all_events if e.status == "taken")
    skipped_today = sum(1 for e in all_events if e.status == "skipped")

    return DailySchedule(
        service_date=target_date,
        recovery_day=day,
        anchor=anchor,
        drop_sessions=drop_sessions,
        tablet_events=tablet_events_sorted,
        care_milestones=care_today,
        summaries=tuple(summaries),
        taken_today=taken_today,
        skipped_today=skipped_today,
        total_today=len(all_events),
        midnight_warning=anchor.crosses_midnight and anchor.source != "compressed",
    )


def now_local(tz_name: str, now_utc: datetime | None = None) -> datetime:
    tz = ZoneInfo(tz_name)
    if now_utc is None:
        return datetime.now(tz)
    return now_utc.astimezone(tz)


def local_ts_for_service_min(service_date: str, minute_offset: int, tz_name: str) -> int:
    tz = ZoneInfo(tz_name)
    d = date.fromisoformat(service_date)
    dt = datetime(d.year, d.month, d.day, 0, 0, tzinfo=tz) + timedelta(minutes=minute_offset)
    return int(dt.timestamp())


def format_ground_truth_overview() -> str:
    """Concise, eye-comfort HTML summary shown immediately on /start and /care."""
    lines = [
        "<b>Prescription Ground Truth (ASA / PRK)</b>",
        "<i>Default lower-bound course (Day 1 = Surgery Day, 30-day months):</i>",
        "",
        "💧 <b>Eye Drops</b>",
        "• <b>Vigamox:</b> Hourly D1, then 6×/day (D2–15 · <i>range 15–20d</i>)",
        "• <b>FLURISONE:</b> 4× M1 → 3× M2 → 2× M3 → 1× M4 (<i>shake well</i>)",
        "• <b>Nevanac:</b> 3×/day (<i>until bottle finished on Day 6+</i>)",
        "• <b>Cequa / Cizia:</b> 2×/day (4 months · <i>switch to Cizia when Cequa ends</i>)",
        "• <b>Trehalube:</b> Hourly D1–2, then 6×/day (6 months)",
        "• <b>Ducira Gel (Day 6+):</b> 2×/day Morning &amp; Night (<i>like kajal, last</i>)",
        "",
        "💊 <b>Tablets &amp; Capsules</b>",
        "• <b>Hifenac-P:</b> 2×/day (D1–2 · 4 tabs · <i>range 2–3d</i>)",
        "• <b>Limcee:</b> 1×/day after lunch (15 tabs · D1–15 · <i>13:30 default</i>)",
        "• <b>BIODEE 60K Cap:</b> 1×/<b>week</b> × 4 wks (Days 1, 8, 15, 22)",
        "",
        f"⏱ <b>Spacing:</b> {DROP_ORDER_NOTE}",
        "🕘 <b>Window:</b> 09:00–21:00 default (flexible daily wake shift)",
        "",
        "🩺 <b>Key Precautions</b>",
        "• Rest 5–6 days · UV/polarized goggles · Never rub eyes for 1 month",
        "• Bath/shower from Day 3 (no water/soap/shampoo in eyes)",
        f"<i>{MEDICAL_DISCLAIMER}</i>",
    ]
    return "\n".join(lines)


def serialize_daily_schedule(schedule: DailySchedule, user: dict[str, Any]) -> dict[str, Any]:
    """Convert DailySchedule into JSON-safe dict for Mini App API."""
    def _dose_dict(d: ScheduledDose) -> dict[str, Any]:
        return {
            "service_date": d.service_date,
            "med_id": d.med_id,
            "name": d.name,
            "short_name": d.short_name,
            "kind": d.kind,
            "order": d.order,
            "slot_index": d.slot_index,
            "total_slots_today": d.total_slots_today,
            "nominal_min": d.nominal_min,
            "nominal_time": format_min(d.nominal_min),
            "guided_min": d.guided_min,
            "guided_time": format_min(d.guided_min),
            "dose_text": d.dose_text,
            "instruction": d.instruction,
            "is_lubricant": d.is_lubricant,
            "status": d.status,
            "actual_ts": d.actual_ts,
            "snooze_until_ts": d.snooze_until_ts,
            "dose_number": d.dose_number,
            "total_doses": d.total_doses,
            "remaining_after_done": d.remaining_after_done,
        }

    return {
        "service_date": schedule.service_date,
        "recovery_day": schedule.recovery_day,
        "anchor": {
            "start_min": schedule.anchor.start_min,
            "span_min": schedule.anchor.span_min,
            "end_min": schedule.anchor.end_min,
            "start_time": format_min(schedule.anchor.start_min, include_next_day=False),
            "end_time": format_min(schedule.anchor.end_min),
            "source": schedule.anchor.source,
            "crosses_midnight": schedule.anchor.crosses_midnight,
        },
        "midnight_warning": schedule.midnight_warning,
        "progress": {
            "taken": schedule.taken_today,
            "skipped": schedule.skipped_today,
            "total": schedule.total_today,
        },
        "drop_sessions": [
            {
                "service_date": s.service_date,
                "session_key": s.session_key,
                "nominal_min": s.nominal_min,
                "nominal_time": format_min(s.nominal_min),
                "all_done": s.all_done,
                "items": [_dose_dict(i) for i in s.items],
            }
            for s in schedule.drop_sessions
        ],
        "tablet_events": [_dose_dict(t) for t in schedule.tablet_events],
        "summaries": [
            {
                "med_id": s.med_id,
                "name": s.name,
                "short_name": s.short_name,
                "kind": s.kind,
                "role": s.role,
                "dose_text": s.dose_text,
                "printed_regimen": s.printed_regimen,
                "instruction": s.instruction,
                "safety_note": s.safety_note,
                "duration_days": s.duration_days,
                "duration_choices": list(s.duration_choices),
                "start_date": s.start_date,
                "end_date": s.end_date,
                "current_day": s.current_day,
                "active_today": s.active_today,
                "completed_course": s.completed_course,
                "phase_label": s.phase_label,
                "times_today": s.times_today,
                "paused": s.paused,
                "total_doses": s.total_doses,
                "taken_offset": s.taken_offset,
                "taken_logged": s.taken_logged,
                "skipped_logged": s.skipped_logged,
                "remaining": s.remaining,
                "days_left": s.days_left,
                "is_lubricant": s.is_lubricant,
            }
            for s in schedule.summaries
        ],
        "care_today": [
            {"key": m.key, "day": m.day, "title": m.title, "body": m.body, "category": m.category}
            for m in schedule.care_milestones
        ],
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
        "user": {
            "user_id": user["user_id"],
            "first_name": user.get("first_name", ""),
            "surgery_date": user["surgery_date"],
            "tz": user["tz"],
            "default_start_min": int(user["default_start_min"]),
            "default_start_time": format_min(int(user["default_start_min"]), include_next_day=False),
            "span_min": int(user["span_min"]),
            "drop_gap_min": int(user["drop_gap_min"]),
            "drop_hold_sec": int(user.get("drop_hold_sec", 7)),
            "eye_close_min": int(user.get("eye_close_min", 3)),
            "cyclosporine_brand": str(user.get("cyclosporine_brand") or "cequa"),
            "step_gap_pings": bool(user["step_gap_pings"]),
            "theme_mode": user["theme_mode"],
            "large_text": bool(user["large_text"]),
            "paused": bool(user["paused"]),
        },
    }
