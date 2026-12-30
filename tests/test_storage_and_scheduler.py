"""Tests for SQLite persistence, undo, idempotent notifications, gap pings, and catch-up."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from hana_drops.schedule_engine import local_ts_for_service_min
from hana_drops.scheduler import run_scheduler_tick
from hana_drops.storage import Storage


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, parse_mode=None, reply_markup=None):
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=len(self.sent))


@pytest.mark.asyncio
async def test_scheduler_idempotent_gap_ping_snooze_and_catchup(tmp_path: Path):
    db_path = tmp_path / "hana.db"
    st = Storage(db_path)
    st.upsert_user(101, first_name="Sultan", default_tz="Asia/Kolkata")
    st.update_user(101, surgery_date="2026-12-21", onboarding_step="done")
    # Second isolated friend on a different surgery day (Day 3 -> shower milestone!)
    st.upsert_user(202, first_name="Friend", default_tz="Asia/Kolkata")
    st.update_user(202, surgery_date="2026-12-19", onboarding_step="done")

    bot = FakeBot()
    # Exact 09:00 IST on 2026-12-21 (Day 1 for user 101, Day 3 for user 202)
    t_0900 = local_ts_for_service_min("2026-12-21", 540, "Asia/Kolkata")
    # Model existing users who joined BEFORE the simulated day started.
    st.conn.execute("UPDATE users SET created_at=?", (t_0900 - 3600,))
    st.conn.commit()
    sent_first = await run_scheduler_tick(bot, st, now_ts=t_0900)
    assert sent_first > 0
    count_after_first = len(bot.sent)

    # Re-running the same tick after restart must NOT double-send!
    st.close()
    st = Storage(db_path)
    sent_second = await run_scheduler_tick(bot, st, now_ts=t_0900 + 30)
    assert sent_second == 0
    assert len(bot.sent) == count_after_first

    # Confirm user 202 got Day 3 shower milestone; user 101 got Day 1 milestone
    u202_msgs = "\n".join(txt for uid, txt in bot.sent if uid == 202)
    u101_msgs = "\n".join(txt for uid, txt in bot.sent if uid == 101)
    assert "Shower Allowed" in u202_msgs
    assert "BIODEE 60K" in u101_msgs

    # Eyes-closed "open your eyes" ping fires for EVERY taken drop (including last drop with no next_med_id).
    st.log_dose(101, "2026-12-21", "vigamox", 0, 540, "taken", actual_ts=t_0900)
    st.schedule_eye_open_ping(
        101, "2026-12-21", "vigamox", 0,
        hold_until_ts=t_0900 + 7,
        due_ts=t_0900 + 7 + 180,
        next_med_id="flurisone",
        next_due_ts=t_0900 + 7 + 300,
    )
    assert await run_scheduler_tick(bot, st, now_ts=t_0900 + 100) == 0
    assert await run_scheduler_tick(bot, st, now_ts=t_0900 + 190) == 1
    assert "open your eyes now" in bot.sent[-1][1]
    assert "FLURISONE" in bot.sent[-1][1]
    assert await run_scheduler_tick(bot, st, now_ts=t_0900 + 195) == 0

    st.log_dose(101, "2026-12-21", "trehalube", 0, 540, "taken", actual_ts=t_0900)
    st.schedule_eye_open_ping(
        101, "2026-12-21", "trehalube", 0,
        hold_until_ts=t_0900 + 7,
        due_ts=t_0900 + 7 + 180,
    )
    assert await run_scheduler_tick(bot, st, now_ts=t_0900 + 190) == 1
    assert "open your eyes now" in bot.sent[-1][1]
    assert "Trehalube" in bot.sent[-1][1]

    # Rapid double-log supersedes older eye-open ping so only ONE alert fires!
    st.log_dose(101, "2026-12-21", "nevanac", 0, 540, "taken", actual_ts=t_0900 + 10)
    st.schedule_eye_open_ping(101, "2026-12-21", "nevanac", 0, t_0900 + 17, t_0900 + 197)
    st.log_dose(101, "2026-12-21", "cequa", 0, 540, "taken", actual_ts=t_0900 + 15)
    st.schedule_eye_open_ping(101, "2026-12-21", "cequa", 0, t_0900 + 22, t_0900 + 202)
    assert await run_scheduler_tick(bot, st, now_ts=t_0900 + 205) == 1
    assert "Cequa" in bot.sent[-1][1]

    # Stale eye-open ping (>2 min late) must NOT fire!
    st.schedule_eye_open_ping(101, "2026-12-21", "cequa", 0, t_0900 + 22, t_0900 + 202)
    assert await run_scheduler_tick(bot, st, now_ts=t_0900 + 600) == 0

    # Undone dose's eye-open ping must NOT fire!
    st.schedule_eye_open_ping(101, "2026-12-21", "flurisone", 0, t_0900 + 600, t_0900 + 780)
    st.reset_dose(101, "2026-12-21", "flurisone", 0)
    assert await run_scheduler_tick(bot, st, now_ts=t_0900 + 785) == 0

    # Schedule a 5-min gap ping and verify it fires at due_ts only once
    st.schedule_gap_ping(101, "2026-12-21", "0900", "flurisone", 0, t_0900 + 300)
    assert await run_scheduler_tick(bot, st, now_ts=t_0900 + 200) == 0
    assert await run_scheduler_tick(bot, st, now_ts=t_0900 + 305) == 1
    assert "FLURISONE" in bot.sent[-1][1]
    assert await run_scheduler_tick(bot, st, now_ts=t_0900 + 315) == 0

    # Schedule a snooze follow-up
    st.log_dose(101, "2026-12-21", "vigamox", 0, 540, "snoozed", actual_ts=t_0900, snooze_until_ts=t_0900 + 900)
    assert await run_scheduler_tick(bot, st, now_ts=t_0900 + 905) == 1
    assert "Postponed reminder" in bot.sent[-1][1]

    # Simulated 2h outage triggers ONE compact catch-up card per user instead of spamming
    before_catchup = len(bot.sent)
    t_1130 = local_ts_for_service_min("2026-12-21", 11 * 60 + 30, "Asia/Kolkata")
    await run_scheduler_tick(bot, st, now_ts=t_1130, missed_grace_min=45)
    u101_catchup = [txt for uid, txt in bot.sent[before_catchup:] if uid == 101 and "Missed window catch-up" in txt]
    assert len(u101_catchup) == 1

    # Undo restores prior dose log state
    st.log_dose(101, "2026-12-21", "limcee", 0, 540, "taken", actual_ts=t_0900)
    assert st.get_day_logs(101, "2026-12-21")[("limcee", 0)]["status"] == "taken"
    assert st.undo_last(101)["action_type"] == "dose"
    assert ("limcee", 0) not in st.get_day_logs(101, "2026-12-21")

    # Brand-new user joining mid-day (17:07 IST) must NOT get "Missed window catch-up" spam for morning slots!
    st.upsert_user(303, first_name="NewFriend", default_tz="Asia/Kolkata")
    st.update_user(303, surgery_date="2026-12-21", onboarding_step="done")
    t_1707 = local_ts_for_service_min("2026-12-21", 17 * 60 + 7, "Asia/Kolkata")
    st.conn.execute("UPDATE users SET created_at=? WHERE user_id=303", (t_1707,))
    st.conn.commit()
    before_new = len(bot.sent)
    await run_scheduler_tick(bot, st, now_ts=t_1707, missed_grace_min=45)
    u303_catchup = [txt for uid, txt in bot.sent[before_new:] if uid == 303 and "Missed window catch-up" in txt]
    assert u303_catchup == []
    st.close()
