"""SQLite (WAL) persistence layer for Hana Drops."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from .ground_truth import DEFAULT_DROP_GAP_MIN, DEFAULT_SPAN_MIN, DEFAULT_START_MIN

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    first_name TEXT NOT NULL DEFAULT '',
    username TEXT NOT NULL DEFAULT '',
    surgery_date TEXT,
    tz TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    default_start_min INTEGER NOT NULL DEFAULT 540,
    span_min INTEGER NOT NULL DEFAULT 720,
    drop_gap_min INTEGER NOT NULL DEFAULT 5,
    drop_hold_sec INTEGER NOT NULL DEFAULT 7,
    eye_close_min INTEGER NOT NULL DEFAULT 3,
    cyclosporine_brand TEXT NOT NULL DEFAULT 'cequa',
    step_gap_pings INTEGER NOT NULL DEFAULT 1,
    theme_mode TEXT NOT NULL DEFAULT 'comfort_dark',
    large_text INTEGER NOT NULL DEFAULT 0,
    paused INTEGER NOT NULL DEFAULT 0,
    onboarding_step TEXT NOT NULL DEFAULT 'surgery_date',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS user_med_overrides (
    user_id INTEGER NOT NULL,
    med_id TEXT NOT NULL,
    duration_days INTEGER,
    taken_offset INTEGER NOT NULL DEFAULT 0,
    paused INTEGER NOT NULL DEFAULT 0,
    preferred_start_min INTEGER,
    custom_note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (user_id, med_id),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS daily_anchors (
    user_id INTEGER NOT NULL,
    service_date TEXT NOT NULL,
    start_min INTEGER NOT NULL,
    span_min INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, service_date),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS dose_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    service_date TEXT NOT NULL,
    med_id TEXT NOT NULL,
    slot_index INTEGER NOT NULL,
    scheduled_min INTEGER NOT NULL,
    status TEXT NOT NULL,
    actual_ts INTEGER,
    snooze_until_ts INTEGER,
    UNIQUE (user_id, service_date, med_id, slot_index),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS pending_gap_pings (
    user_id INTEGER NOT NULL,
    service_date TEXT NOT NULL,
    session_key TEXT NOT NULL,
    next_med_id TEXT NOT NULL,
    next_slot_index INTEGER NOT NULL,
    due_ts INTEGER NOT NULL,
    sent INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, service_date, session_key, next_med_id),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sent_notifications (
    user_id INTEGER NOT NULL,
    service_date TEXT NOT NULL,
    event_key TEXT NOT NULL,
    message_id INTEGER,
    sent_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, service_date, event_key),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS action_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    action_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS pending_eye_pings (
    user_id INTEGER NOT NULL,
    service_date TEXT NOT NULL,
    med_id TEXT NOT NULL,
    slot_index INTEGER NOT NULL,
    hold_until_ts INTEGER NOT NULL,
    due_ts INTEGER NOT NULL,
    next_med_id TEXT,
    next_due_ts INTEGER,
    sent INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, service_date, med_id, slot_index),
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_dose_logs_user_date ON dose_logs(user_id, service_date);
CREATE INDEX IF NOT EXISTS idx_gap_pings_due ON pending_gap_pings(sent, due_ts);
CREATE INDEX IF NOT EXISTS idx_eye_pings_due ON pending_eye_pings(sent, due_ts);
"""


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class Storage:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self.conn.execute("PRAGMA busy_timeout=5000;")
        self.conn.executescript(SCHEMA_SQL)
        # Safe additive migrations for existing databases.
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(users)").fetchall()}
        if "drop_hold_sec" not in cols:
            self.conn.execute("ALTER TABLE users ADD COLUMN drop_hold_sec INTEGER NOT NULL DEFAULT 7")
        if "eye_close_min" not in cols:
            self.conn.execute("ALTER TABLE users ADD COLUMN eye_close_min INTEGER NOT NULL DEFAULT 3")
        if "cyclosporine_brand" not in cols:
            self.conn.execute("ALTER TABLE users ADD COLUMN cyclosporine_brand TEXT NOT NULL DEFAULT 'cequa'")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # -- Users ----------------------------------------------------------------

    def upsert_user(
        self,
        user_id: int,
        *,
        first_name: str = "",
        username: str = "",
        default_tz: str = "Asia/Kolkata",
    ) -> dict[str, Any]:
        now = int(time.time())
        existing = self.get_user(user_id)
        if existing:
            self.conn.execute(
                "UPDATE users SET first_name=?, username=?, updated_at=? WHERE user_id=?",
                (first_name or existing["first_name"], username or existing["username"], now, user_id),
            )
        else:
            self.conn.execute(
                """INSERT INTO users
                   (user_id, first_name, username, tz, default_start_min, span_min, drop_gap_min, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    user_id,
                    first_name,
                    username,
                    default_tz,
                    DEFAULT_START_MIN,
                    DEFAULT_SPAN_MIN,
                    DEFAULT_DROP_GAP_MIN,
                    now,
                    now,
                ),
            )
        self.conn.commit()
        return self.get_user(user_id)  # type: ignore[return-value]

    def get_user(self, user_id: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
        return _row_to_dict(row)

    def list_active_users(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM users WHERE surgery_date IS NOT NULL AND paused=0 AND onboarding_step='done'"
        ).fetchall()
        return [dict(r) for r in rows]

    def update_user(self, user_id: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "first_name",
            "username",
            "surgery_date",
            "tz",
            "default_start_min",
            "span_min",
            "drop_gap_min",
            "drop_hold_sec",
            "eye_close_min",
            "cyclosporine_brand",
            "step_gap_pings",
            "theme_mode",
            "large_text",
            "paused",
            "onboarding_step",
        }
        clean = {k: v for k, v in fields.items() if k in allowed}
        if not clean:
            return self.get_user(user_id)
        clean["updated_at"] = int(time.time())
        cols = ", ".join(f"{k}=?" for k in clean)
        vals = list(clean.values()) + [user_id]
        self.conn.execute(f"UPDATE users SET {cols} WHERE user_id=?", vals)
        self.conn.commit()
        return self.get_user(user_id)

    # -- Medication Overrides -------------------------------------------------

    def get_overrides(self, user_id: int) -> dict[str, dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM user_med_overrides WHERE user_id=?", (user_id,)
        ).fetchall()
        return {r["med_id"]: dict(r) for r in rows}

    def set_med_override(
        self,
        user_id: int,
        med_id: str,
        *,
        duration_days: int | None = None,
        taken_offset: int | None = None,
        paused: bool | None = None,
        preferred_start_min: int | None = None,
        custom_note: str | None = None,
    ) -> None:
        existing = self.conn.execute(
            "SELECT * FROM user_med_overrides WHERE user_id=? AND med_id=?",
            (user_id, med_id),
        ).fetchone()
        cur = dict(existing) if existing else {
            "duration_days": None,
            "taken_offset": 0,
            "paused": 0,
            "preferred_start_min": None,
            "custom_note": "",
        }
        if duration_days is not None:
            cur["duration_days"] = int(duration_days)
        if taken_offset is not None:
            cur["taken_offset"] = max(0, int(taken_offset))
        if paused is not None:
            cur["paused"] = 1 if paused else 0
        if preferred_start_min is not None:
            cur["preferred_start_min"] = int(preferred_start_min)
        if custom_note is not None:
            cur["custom_note"] = str(custom_note)[:240]

        self.conn.execute(
            """INSERT INTO user_med_overrides
               (user_id, med_id, duration_days, taken_offset, paused, preferred_start_min, custom_note)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id, med_id) DO UPDATE SET
                 duration_days=excluded.duration_days,
                 taken_offset=excluded.taken_offset,
                 paused=excluded.paused,
                 preferred_start_min=excluded.preferred_start_min,
                 custom_note=excluded.custom_note""",
            (
                user_id,
                med_id,
                cur["duration_days"],
                cur["taken_offset"],
                cur["paused"],
                cur["preferred_start_min"],
                cur["custom_note"],
            ),
        )
        self.conn.commit()

    # -- Daily Anchors --------------------------------------------------------

    def get_anchor(self, user_id: int, service_date: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM daily_anchors WHERE user_id=? AND service_date=?",
            (user_id, service_date),
        ).fetchone()
        return _row_to_dict(row)

    def set_anchor(
        self,
        user_id: int,
        service_date: str,
        start_min: int,
        span_min: int,
        source: str = "manual",
        *,
        record_undo: bool = True,
    ) -> None:
        prev = self.get_anchor(user_id, service_date)
        now = int(time.time())
        self.conn.execute(
            """INSERT INTO daily_anchors (user_id, service_date, start_min, span_min, source, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id, service_date) DO UPDATE SET
                 start_min=excluded.start_min,
                 span_min=excluded.span_min,
                 source=excluded.source,
                 updated_at=excluded.updated_at""",
            (user_id, service_date, int(start_min), int(span_min), source, now),
        )
        # Clear unsent future session/tablet notification keys when re-anchoring so new times fire.
        # Keep already-sent dose confirmations intact by keying rescheduled sessions differently.
        if record_undo:
            self._push_history(
                user_id,
                "anchor",
                {"service_date": service_date, "prev": prev},
            )
        self.conn.commit()

    def clear_anchor(self, user_id: int, service_date: str) -> None:
        self.conn.execute(
            "DELETE FROM daily_anchors WHERE user_id=? AND service_date=?",
            (user_id, service_date),
        )
        self.conn.commit()

    # -- Dose Logs ------------------------------------------------------------

    def get_day_logs(self, user_id: int, service_date: str) -> dict[tuple[str, int], dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM dose_logs WHERE user_id=? AND service_date=?",
            (user_id, service_date),
        ).fetchall()
        return {(r["med_id"], int(r["slot_index"])): dict(r) for r in rows}

    def get_cumulative_counts(self, user_id: int) -> dict[str, dict[str, int]]:
        rows = self.conn.execute(
            """SELECT med_id, status, COUNT(*) AS cnt
               FROM dose_logs
               WHERE user_id=? AND status IN ('taken', 'skipped')
               GROUP BY med_id, status""",
            (user_id,),
        ).fetchall()
        out: dict[str, dict[str, int]] = {}
        for r in rows:
            out.setdefault(r["med_id"], {})[r["status"]] = int(r["cnt"])
        return out

    def log_dose(
        self,
        user_id: int,
        service_date: str,
        med_id: str,
        slot_index: int,
        scheduled_min: int,
        status: str,
        *,
        actual_ts: int | None = None,
        snooze_until_ts: int | None = None,
        record_undo: bool = True,
    ) -> dict[str, Any]:
        prev = _row_to_dict(
            self.conn.execute(
                "SELECT * FROM dose_logs WHERE user_id=? AND service_date=? AND med_id=? AND slot_index=?",
                (user_id, service_date, med_id, slot_index),
            ).fetchone()
        )
        now = int(time.time())
        ts = actual_ts if actual_ts is not None else now
        self.conn.execute(
            """INSERT INTO dose_logs
               (user_id, service_date, med_id, slot_index, scheduled_min, status, actual_ts, snooze_until_ts)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(user_id, service_date, med_id, slot_index) DO UPDATE SET
                 scheduled_min=excluded.scheduled_min,
                 status=excluded.status,
                 actual_ts=excluded.actual_ts,
                 snooze_until_ts=excluded.snooze_until_ts""",
            (user_id, service_date, med_id, slot_index, scheduled_min, status, ts, snooze_until_ts),
        )
        # Clear any pending gap ping targeting this med/slot once it is completed or skipped.
        if status in ("taken", "skipped"):
            self.conn.execute(
                """UPDATE pending_gap_pings SET sent=1
                   WHERE user_id=? AND service_date=? AND next_med_id=? AND next_slot_index=?""",
                (user_id, service_date, med_id, slot_index),
            )
        if record_undo:
            self._push_history(
                user_id,
                "dose",
                {
                    "service_date": service_date,
                    "med_id": med_id,
                    "slot_index": slot_index,
                    "prev": prev,
                },
            )
        self.conn.commit()
        return _row_to_dict(
            self.conn.execute(
                "SELECT * FROM dose_logs WHERE user_id=? AND service_date=? AND med_id=? AND slot_index=?",
                (user_id, service_date, med_id, slot_index),
            ).fetchone()
        )  # type: ignore[return-value]

    def reset_dose(
        self,
        user_id: int,
        service_date: str,
        med_id: str,
        slot_index: int,
    ) -> None:
        """Undo a specific logged dose and cancel any pending eye/gap pings for or triggered by it."""
        self.conn.execute(
            "DELETE FROM dose_logs WHERE user_id=? AND service_date=? AND med_id=? AND slot_index=?",
            (user_id, service_date, med_id, slot_index),
        )
        # Cancel any gap ping that was queued by this drop's eye-open record.
        linked = self.conn.execute(
            "SELECT next_med_id, next_due_ts FROM pending_eye_pings WHERE user_id=? AND service_date=? AND med_id=? AND slot_index=?",
            (user_id, service_date, med_id, slot_index),
        ).fetchone()
        if linked and linked["next_med_id"]:
            self.conn.execute(
                "UPDATE pending_gap_pings SET sent=1 WHERE user_id=? AND service_date=? AND next_med_id=? AND due_ts=?",
                (user_id, service_date, linked["next_med_id"], linked["next_due_ts"]),
            )
        self.conn.execute(
            "UPDATE pending_eye_pings SET sent=1 WHERE user_id=? AND service_date=? AND med_id=? AND slot_index=?",
            (user_id, service_date, med_id, slot_index),
        )
        self.conn.execute(
            "UPDATE pending_gap_pings SET sent=1 WHERE user_id=? AND service_date=? AND next_med_id=? AND next_slot_index=?",
            (user_id, service_date, med_id, slot_index),
        )
        self.conn.commit()

    def list_due_snoozes(self, now_ts: int) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT * FROM dose_logs
               WHERE status='snoozed' AND snooze_until_ts IS NOT NULL AND snooze_until_ts <= ?""",
            (now_ts,),
        ).fetchall()
        return [dict(r) for r in rows]

    def clear_snooze_trigger(self, log_id: int) -> None:
        self.conn.execute(
            "UPDATE dose_logs SET snooze_until_ts=NULL WHERE id=?",
            (log_id,),
        )
        self.conn.commit()

    def count_taken_for_date(self, user_id: int, service_date: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM dose_logs WHERE user_id=? AND service_date=? AND status='taken'",
            (user_id, service_date),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    # -- Pending 5-min Gap Pings ----------------------------------------------

    def schedule_gap_ping(
        self,
        user_id: int,
        service_date: str,
        session_key: str,
        next_med_id: str,
        next_slot_index: int,
        due_ts: int,
    ) -> None:
        self.conn.execute(
            """INSERT INTO pending_gap_pings
               (user_id, service_date, session_key, next_med_id, next_slot_index, due_ts, sent)
               VALUES (?, ?, ?, ?, ?, ?, 0)
               ON CONFLICT(user_id, service_date, session_key, next_med_id) DO UPDATE SET
                 next_slot_index=excluded.next_slot_index,
                 due_ts=excluded.due_ts,
                 sent=0""",
            (user_id, service_date, session_key, next_med_id, next_slot_index, due_ts),
        )
        self.conn.commit()

    def list_due_gap_pings(self, now_ts: int) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM pending_gap_pings WHERE sent=0 AND due_ts <= ?",
            (now_ts,),
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_gap_ping_sent(
        self, user_id: int, service_date: str, session_key: str, next_med_id: str
    ) -> None:
        self.conn.execute(
            """UPDATE pending_gap_pings SET sent=1
               WHERE user_id=? AND service_date=? AND session_key=? AND next_med_id=?""",
            (user_id, service_date, session_key, next_med_id),
        )
        self.conn.commit()

    def get_active_gap_pings(self, user_id: int, service_date: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM pending_gap_pings WHERE user_id=? AND service_date=? AND sent=0 ORDER BY due_ts ASC",
            (user_id, service_date),
        ).fetchall()
        return [dict(r) for r in rows]

    # -- Pending Eyes-Closed "Open Eyes" Pings --------------------------------

    def schedule_eye_open_ping(
        self,
        user_id: int,
        service_date: str,
        med_id: str,
        slot_index: int,
        hold_until_ts: int,
        due_ts: int,
        *,
        next_med_id: str | None = None,
        next_due_ts: int | None = None,
    ) -> None:
        # Supersede any earlier pending eye-open ping for this user/day so rapid taps
        # never stack multiple "open your eyes now!" notifications seconds apart.
        self.conn.execute(
            "UPDATE pending_eye_pings SET sent=1 WHERE user_id=? AND service_date=? AND sent=0",
            (user_id, service_date),
        )
        self.conn.execute(
            """INSERT INTO pending_eye_pings
               (user_id, service_date, med_id, slot_index, hold_until_ts, due_ts, next_med_id, next_due_ts, sent)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
               ON CONFLICT(user_id, service_date, med_id, slot_index) DO UPDATE SET
                 hold_until_ts=excluded.hold_until_ts,
                 due_ts=excluded.due_ts,
                 next_med_id=excluded.next_med_id,
                 next_due_ts=excluded.next_due_ts,
                 sent=0""",
            (user_id, service_date, med_id, slot_index, hold_until_ts, due_ts, next_med_id, next_due_ts),
        )
        self.conn.commit()

    def list_due_eye_pings(self, now_ts: int) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM pending_eye_pings WHERE sent=0 AND due_ts <= ?",
            (now_ts,),
        ).fetchall()
        return [dict(r) for r in rows]

    def mark_eye_ping_sent(
        self, user_id: int, service_date: str, med_id: str, slot_index: int
    ) -> None:
        self.conn.execute(
            """UPDATE pending_eye_pings SET sent=1
               WHERE user_id=? AND service_date=? AND med_id=? AND slot_index=?""",
            (user_id, service_date, med_id, slot_index),
        )
        self.conn.commit()

    def get_active_eye_pings(self, user_id: int, service_date: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM pending_eye_pings WHERE user_id=? AND service_date=? AND sent=0 ORDER BY due_ts DESC",
            (user_id, service_date),
        ).fetchall()
        return [dict(r) for r in rows]

    # -- Idempotent Notification Ledger --------------------------------------

    def was_notified(self, user_id: int, service_date: str, event_key: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM sent_notifications WHERE user_id=? AND service_date=? AND event_key=?",
            (user_id, service_date, event_key),
        ).fetchone()
        return row is not None

    def mark_notified(
        self,
        user_id: int,
        service_date: str,
        event_key: str,
        message_id: int | None = None,
    ) -> bool:
        """Atomically claim notification key; returns False if already sent."""
        now = int(time.time())
        cur = self.conn.execute(
            """INSERT OR IGNORE INTO sent_notifications (user_id, service_date, event_key, message_id, sent_at)
               VALUES (?, ?, ?, ?, ?)""",
            (user_id, service_date, event_key, message_id, now),
        )
        self.conn.commit()
        return cur.rowcount == 1

    # -- Undo History ---------------------------------------------------------

    def _push_history(self, user_id: int, action_type: str, payload: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO action_history (user_id, action_type, payload_json, created_at) VALUES (?, ?, ?, ?)",
            (user_id, action_type, json.dumps(payload), int(time.time())),
        )
        # Keep history bounded per user.
        self.conn.execute(
            """DELETE FROM action_history WHERE user_id=? AND id NOT IN (
                 SELECT id FROM action_history WHERE user_id=? ORDER BY id DESC LIMIT 30
               )""",
            (user_id, user_id),
        )

    def undo_last(self, user_id: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM action_history WHERE user_id=? ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if not row:
            return None
        action_type = row["action_type"]
        payload = json.loads(row["payload_json"])
        self.conn.execute("DELETE FROM action_history WHERE id=?", (row["id"],))

        if action_type == "dose":
            prev = payload.get("prev")
            if prev:
                self.conn.execute(
                    """INSERT INTO dose_logs
                       (user_id, service_date, med_id, slot_index, scheduled_min, status, actual_ts, snooze_until_ts)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(user_id, service_date, med_id, slot_index) DO UPDATE SET
                         scheduled_min=excluded.scheduled_min,
                         status=excluded.status,
                         actual_ts=excluded.actual_ts,
                         snooze_until_ts=excluded.snooze_until_ts""",
                    (
                        user_id,
                        prev["service_date"],
                        prev["med_id"],
                        prev["slot_index"],
                        prev["scheduled_min"],
                        prev["status"],
                        prev["actual_ts"],
                        prev["snooze_until_ts"],
                    ),
                )
            else:
                self.conn.execute(
                    "DELETE FROM dose_logs WHERE user_id=? AND service_date=? AND med_id=? AND slot_index=?",
                    (user_id, payload["service_date"], payload["med_id"], payload["slot_index"]),
                )
        elif action_type == "anchor":
            prev = payload.get("prev")
            if prev:
                self.conn.execute(
                    """INSERT INTO daily_anchors (user_id, service_date, start_min, span_min, source, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(user_id, service_date) DO UPDATE SET
                         start_min=excluded.start_min,
                         span_min=excluded.span_min,
                         source=excluded.source,
                         updated_at=excluded.updated_at""",
                    (
                        user_id,
                        prev["service_date"],
                        prev["start_min"],
                        prev["span_min"],
                        prev["source"],
                        prev["updated_at"],
                    ),
                )
            else:
                self.conn.execute(
                    "DELETE FROM daily_anchors WHERE user_id=? AND service_date=?",
                    (user_id, payload["service_date"]),
                )

        self.conn.commit()
        return {"action_type": action_type, "payload": payload}
