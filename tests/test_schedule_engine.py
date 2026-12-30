"""Unit tests for the pure scheduling engine, lower-bound rules, and safety regressions."""

from hana_drops.ground_truth import MED_BY_ID
from hana_drops.schedule_engine import (
    active_phase,
    build_daily_schedule,
    compressed_span_for_start,
    compute_slots,
    compute_summaries,
    format_min,
    pick_current_drop_session,
    total_prescribed_doses,
)


def _user(surgery_date: str = "2026-12-21", **extra) -> dict:
    base = {
        "user_id": 1,
        "first_name": "Sultan",
        "surgery_date": surgery_date,
        "tz": "Asia/Kolkata",
        "default_start_min": 540,  # 09:00
        "span_min": 720,           # 12h
        "drop_gap_min": 5,
        "step_gap_pings": 1,
        "theme_mode": "comfort_dark",
        "large_text": 0,
        "paused": 0,
    }
    base.update(extra)
    return base


def test_default_9_to_9_slots_for_all_frequencies():
    # Hourly: 13 slots inclusive 09:00..21:00
    vg_d1 = active_phase(MED_BY_ID["vigamox"], 1, 15)
    assert vg_d1 is not None
    hourly = compute_slots(540, 720, vg_d1)
    assert len(hourly) == 13
    assert format_min(hourly[0]) == "09:00"
    assert format_min(hourly[-1]) == "21:00"

    # 6x/day: rounded to 5m across 09:00..21:00
    vg_d2 = active_phase(MED_BY_ID["vigamox"], 2, 15)
    assert [format_min(m) for m in compute_slots(540, 720, vg_d2)] == [
        "09:00", "11:25", "13:50", "16:10", "18:35", "21:00"
    ]

    # 4x, 3x, 2x, 1x
    assert [format_min(m) for m in compute_slots(540, 720, active_phase(MED_BY_ID["flurisone"], 1, 120))] == [
        "09:00", "13:00", "17:00", "21:00"
    ]
    assert [format_min(m) for m in compute_slots(540, 720, active_phase(MED_BY_ID["flurisone"], 31, 120))] == [
        "09:00", "15:00", "21:00"
    ]
    assert [format_min(m) for m in compute_slots(540, 720, active_phase(MED_BY_ID["flurisone"], 61, 120))] == [
        "09:00", "21:00"
    ]
    assert [format_min(m) for m in compute_slots(540, 720, active_phase(MED_BY_ID["flurisone"], 91, 120))] == [
        "09:00"
    ]


def test_late_wake_1030_to_2230_and_next_day_reset():
    u = _user("2026-12-21")
    anchor = {"service_date": "2026-12-22", "start_min": 630, "span_min": 720, "source": "confirmed"}
    sched_shifted = build_daily_schedule(u, {}, anchor, {}, {}, "2026-12-22")
    assert format_min(sched_shifted.anchor.start_min) == "10:30"
    assert format_min(sched_shifted.anchor.end_min) == "22:30"
    # Vigamox Day 2 is 6x/day across 10:30..22:30
    vg_slots = [
        i.nominal_min
        for s in sched_shifted.drop_sessions
        for i in s.items
        if i.med_id == "vigamox"
    ]
    assert [format_min(m) for m in vg_slots] == [
        "10:30", "12:55", "15:20", "17:40", "20:05", "22:30"
    ]

    # Next day without anchor row reverts cleanly to 09:00..21:00
    sched_next = build_daily_schedule(u, {}, None, {}, {}, "2026-12-23")
    assert format_min(sched_next.anchor.start_min) == "09:00"
    assert format_min(sched_next.anchor.end_min) == "21:00"


def test_midnight_crossing_and_compress():
    u = _user("2026-12-21")
    late_anchor = {"service_date": "2026-12-21", "start_min": 840, "span_min": 720, "source": "manual"}  # 14:00 -> 02:00
    sched = build_daily_schedule(u, {}, late_anchor, {}, {}, "2026-12-21")
    assert sched.midnight_warning is True
    assert format_min(sched.anchor.end_min) == "02:00 (+1d)"

    comp_span = compressed_span_for_start(840)
    comp_anchor = {"service_date": "2026-12-21", "start_min": 840, "span_min": comp_span, "source": "compressed"}
    sched_comp = build_daily_schedule(u, {}, comp_anchor, {}, {}, "2026-12-21")
    assert sched_comp.midnight_warning is False
    assert format_min(sched_comp.anchor.end_min) == "23:55"


def test_biodee_60k_strictly_weekly_safety_regression():
    spec = MED_BY_ID["biodee_60k"]
    assert total_prescribed_doses(spec, 28) == 4
    active_days = [d for d in range(1, 35) if active_phase(spec, d, 28) is not None]
    assert active_days == [1, 8, 15, 22]


def test_lower_bound_defaults_and_taper_boundaries():
    assert MED_BY_ID["vigamox"].default_duration_days == 15
    assert MED_BY_ID["nevanac"].default_duration_days == 30  # active until marked finished (30d ceiling)
    assert MED_BY_ID["cequa"].default_duration_days == 120
    assert MED_BY_ID["ducira_gel"].default_duration_days == 65
    assert MED_BY_ID["hifenac_p"].default_duration_days == 2
    assert total_prescribed_doses(MED_BY_ID["hifenac_p"], 2) == 4
    assert total_prescribed_doses(MED_BY_ID["hifenac_p"], 3) == 6
    assert total_prescribed_doses(MED_BY_ID["limcee"], 15) == 15

    # Vigamox D1 hourly, D2 6x, D15 active, D16 done
    assert active_phase(MED_BY_ID["vigamox"], 1, 15).hourly is True
    assert active_phase(MED_BY_ID["vigamox"], 2, 15).times_per_day == 6
    assert active_phase(MED_BY_ID["vigamox"], 15, 15) is not None
    assert active_phase(MED_BY_ID["vigamox"], 16, 15) is None

    # Trehalube D1-2 hourly, D3-180 6x, D181 done
    assert active_phase(MED_BY_ID["trehalube"], 2, 180).hourly is True
    assert active_phase(MED_BY_ID["trehalube"], 3, 180).times_per_day == 6
    assert active_phase(MED_BY_ID["trehalube"], 180, 180) is not None
    assert active_phase(MED_BY_ID["trehalube"], 181, 180) is None

    # FLURISONE 30-day blocks: 4 -> 3 -> 2 -> 1 -> done
    fl = MED_BY_ID["flurisone"]
    assert active_phase(fl, 30, 120).times_per_day == 4
    assert active_phase(fl, 31, 120).times_per_day == 3
    assert active_phase(fl, 60, 120).times_per_day == 3
    assert active_phase(fl, 61, 120).times_per_day == 2
    assert active_phase(fl, 90, 120).times_per_day == 2
    assert active_phase(fl, 91, 120).times_per_day == 1
    assert active_phase(fl, 120, 120).times_per_day == 1
    assert active_phase(fl, 121, 120) is None


def test_drop_session_order_and_5_min_spacing():
    u = _user("2026-12-21")
    sched = build_daily_schedule(u, {}, None, {}, {}, "2026-12-21")
    first = sched.drop_sessions[0]
    assert [i.med_id for i in first.items] == [
        "vigamox", "flurisone", "nevanac", "cequa", "trehalube"
    ]
    assert [format_min(i.guided_min) for i in first.items] == [
        "09:00", "09:05", "09:10", "09:15", "09:20"
    ]
    assert first.items[-1].is_lubricant is True


def test_midday_reanchor_preserves_taken_slot_and_tablet_skip_count():
    u = _user("2026-12-21")
    logs = {
        ("hifenac_p", 0): {"status": "skipped", "actual_ts": 100, "snooze_until_ts": None},
        ("vigamox", 0): {"status": "taken", "actual_ts": 100, "snooze_until_ts": None},
    }
    anchor = {"service_date": "2026-12-21", "start_min": 630, "span_min": 720, "source": "confirmed"}
    cum = {"vigamox": {"taken": 1}, "hifenac_p": {"skipped": 1}}
    sched = build_daily_schedule(u, {}, anchor, logs, cum, "2026-12-21")

    # Slot 0 of Vigamox stays taken
    vg0 = next(i for s in sched.drop_sessions for i in s.items if i.med_id == "vigamox" and i.slot_index == 0)
    assert vg0.status == "taken"

    # Skipped Hifenac-P pill is NOT subtracted from physical remaining count!
    hp_sum = next(s for s in sched.summaries if s.med_id == "hifenac_p")
    assert hp_sum.remaining == 4
    assert hp_sum.skipped_logged == 1
    hp_slot1 = next(t for t in sched.tablet_events if t.med_id == "hifenac_p" and t.slot_index == 1)
    assert hp_slot1.remaining_after_done == 3
    # With mid-course taken_offset = 2 on Limcee, remaining drops accurately
    sums = compute_summaries("2026-12-21", "2026-12-23", {"limcee": {"taken_offset": 2}}, {"limcee": {"taken": 1}})
    lm = next(s for s in sums if s.med_id == "limcee")
    assert lm.remaining == 12


def test_current_ist_time_distinguishes_earlier_vs_due_now_vs_upcoming():
    u = _user("2026-12-21")
    sched = build_daily_schedule(u, {}, None, {}, {}, "2026-12-29")  # Day 9
    # At 17:07 IST (1027 min), 17:00 FLURISONE is due_now (NOT morning 09:00!)
    focus, kind, earlier = pick_current_drop_session(sched.drop_sessions, 17 * 60 + 7)
    assert focus is not None
    assert kind == "due_now"
    assert focus.nominal_time == "17:00"
    assert len(earlier) >= 4
    assert earlier[0].nominal_time == "09:00"

    # At 17:40 IST (after 17:00 window), focus moves to 18:35 upcoming
    focus2, kind2, earlier2 = pick_current_drop_session(sched.drop_sessions, 17 * 60 + 40)
    assert focus2 is not None
    assert kind2 == "upcoming"
    assert focus2.nominal_time == "18:35"
    assert any(s.nominal_time == "17:00" for s in earlier2)


def test_day6_cizia_switch_and_ducira_gel_last():
    u_cequa = _user("2026-12-21", cyclosporine_brand="cequa")
    # Day 5: Ducira Gel must NOT be active yet
    d5 = build_daily_schedule(u_cequa, {}, None, {}, {}, "2026-12-25")
    assert all(i.med_id != "ducira_gel" for s in d5.drop_sessions for i in s.items)

    # Day 6 (BCL removal): Ducira Gel starts strictly M-N LAST after Trehalube
    d6 = build_daily_schedule(u_cequa, {}, None, {}, {}, "2026-12-26")
    morning = d6.drop_sessions[0]
    night = d6.drop_sessions[-1]
    assert [i.med_id for i in morning.items] == [
        "vigamox", "flurisone", "nevanac", "cequa", "trehalube", "ducira_gel"
    ]
    assert [format_min(i.guided_min) for i in morning.items] == [
        "09:00", "09:05", "09:10", "09:15", "09:20", "09:25"
    ]
    assert night.items[-1].med_id == "ducira_gel"
    assert night.items[-2].med_id == "trehalube"
    # Mid-day sessions must NOT contain Ducira Gel
    mid_items = [i.med_id for s in d6.drop_sessions[1:-1] for i in s.items]
    assert "ducira_gel" not in mid_items

    # Switching to Cizia replaces Cequa display name in-place with zero duplicate slots
    u_cizia = _user("2026-12-21", cyclosporine_brand="cizia")
    d6_cizia = build_daily_schedule(u_cizia, {}, None, {}, {}, "2026-12-26")
    cyc = [i for i in d6_cizia.drop_sessions[0].items if i.med_id == "cequa"]
    assert len(cyc) == 1
    assert cyc[0].name == "Cizia Eye Drops"
    assert cyc[0].short_name == "Cizia"


def test_postpone_duration_parser_and_callback_length():
    from hana_drops.bot import _parse_minutes_input, _postpone_picker_keyboard

    assert _parse_minutes_input("20") == 20
    assert _parse_minutes_input("45m") == 45
    assert _parse_minutes_input("1h") == 60
    assert _parse_minutes_input("2 h") == 120
    assert _parse_minutes_input("30min") == 30
    assert _parse_minutes_input("0") is None
    assert _parse_minutes_input("300") is None
    assert _parse_minutes_input("abc") is None

    kb = _postpone_picker_keyboard("261230", "fl", 12)
    for row in kb.inline_keyboard:
        for btn in row:
            assert len(btn.callback_data.encode("utf-8")) <= 64


def test_is_live_drop_window_blocks_retroactive_timers():
    from hana_drops.schedule_engine import is_live_drop_window

    # Morning 10:50 logged at 18:46 -> NOT live (no eyes-closed or gap pings!)
    assert is_live_drop_window(10 * 60 + 50, 18 * 60 + 46) is False
    # Afternoon 13:15 logged at 18:40 -> NOT live
    assert is_live_drop_window(13 * 60 + 15, 18 * 60 + 40) is False
    # Current 18:00 logged at 18:39 (39m late <= 45m grace) -> LIVE
    assert is_live_drop_window(18 * 60, 18 * 60 + 39) is True
    # Current 18:50 logged on time at 18:51 -> LIVE
    assert is_live_drop_window(18 * 60 + 50, 18 * 60 + 51) is True
    # Upcoming 20:25 taken early at 20:10 -> LIVE
    assert is_live_drop_window(20 * 60 + 25, 20 * 60 + 10) is True



