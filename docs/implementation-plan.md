# Hana Drops — Implementation Plan

This document mirrors the approved engineering plan for **Hana Drops** (`@Hana_Drops_Bot`), a multi-user Telegram bot and eye-comfort Telegram Mini App for post-surgery **Advanced Surface Ablation / PRK** medication scheduling.

---

## 1. Locked-In Product Decisions

- **Public repo hygiene:** Prescription photo omitted; clinic phone number and street address redacted. No secrets or raw server IPs in source control.
- **Ground truth first:** Every new user sees the full medication course and post-op precautions immediately during `/start` onboarding before choosing their surgery date.
- **Day & month rules:** Surgery Day = **Day 1**; months use **30-day blocks** (`D1–30`, `D31–60`, `D61–90`, `D91–120`, `D1–180`).
- **Lower-bound defaults (cost-conscious, editable per user):**
  - `Vigamox`: **15 days** total (Day 1 hourly, Days 2–15 6×/day)
  - `FLURISONE E/D`: **120 days** (4× → 3× → 2× → 1× per 30-day month)
  - `Nevanac`: **15 days** (3×/day)
  - `Trehalube E/D`: **180 days** (Days 1–2 hourly, Days 3–180 6×/day)
  - `Cequa E/D`: **120 days** (4 months, 2×/day)
  - `Hifenac-P`: **2 days** (4 tablets, 2×/day)
  - `Limcee`: **15 days** (15 tablets, 1×/day)
  - `BIODEE 60K Cap`: **4 weeks** (4 capsules total — **once a week** on Days 1, 8, 15, 22)
- **Dynamic 12-hour window:** Default `09:00–21:00` (`Asia/Kolkata`). If the first morning batch is logged late (e.g., `10:30`), the bot asks confirmation before shifting (`[Shift to 10:30–22:30]` vs `[Keep 9:00–21:00]`). Next day resets back to `09:00–21:00`. Late anchors crossing midnight show a gentle warning + 1-tap `Compress before midnight`.
- **Multi-drop clinical spacing:** Co-scheduled drops cluster into one session card, ordered **`Vigamox` → `FLURISONE` *(shake well)* → `Nevanac` *(shake well if instructed)* → `Cequa` → `Trehalube` *(last)***, **5 minutes apart**, with step-by-step 5-minute follow-up pings after each `Done` (toggleable in Settings).
- **Tablets & remaining counts:** Every tablet ping shows medication name, dose number / total, and exact remaining count (`total_doses - taken_offset - taken_count`), with skipped doses tracked separately so counts stay honest.
- **Care milestones:** One gentle daily milestone tip plus full reference in the Care tab and `/care`.
- **Multi-user isolation:** Open to any friend via bot link; all schedules, logs, and settings are strictly scoped by Telegram `user_id`.

---

## 2. Architecture

Single lightweight **Python 3.12** service running on `hyd2` (`systemd`, port `8095`) with SQLite (WAL mode) and zero frontend build step:

```text
Telegram User (Chat + Mini App)
  ├── Bot API long polling ──────► hana_drops/bot.py + scheduler.py
  └── HTTPS Mini App ────────────► Cloudflare Worker Proxy (hana-drops.byflow.workers.dev)
                                     └──► cloudflared tunnel ──► hyd2:8095 (aiohttp)
                                                                    ├── /api/* (initData HMAC auth)
                                                                    └── webapp/ (static HTML/CSS/JS)
```

### Runtime Dependencies
- `python-telegram-bot>=21.6`
- `aiohttp>=3.11`
- `tzdata`
- Standard library: `sqlite3`, `hmac`, `hashlib`, `zoneinfo`, `datetime`, `asyncio`

### Secrets (Infisical Vault — never committed)
- `Hana_Drops_Telegram_Bot_API_Token` (`Silicon-Box-Vault`, environment `prod`)
- `TUNNEL_REG_SECRET` (shared bearer secret protecting Worker KV tunnel registration endpoint, injected at runtime)

---

## 3. Repository Layout

```text
Hana_Drops/
├── docs/
│   ├── prescription-ground-truth.md   # Verbatim redacted ground truth & safety notes
│   └── implementation-plan.md         # This technical plan
├── hana_drops/
│   ├── __init__.py
│   ├── config.py                      # Env config loader (fail-fast, zero secret logging)
│   ├── ground_truth.py                # Typed single source of truth (8 meds + milestones)
│   ├── schedule_engine.py             # Pure math: 12h anchor, spacing, clustering, counts
│   ├── storage.py                     # SQLite WAL schema & CRUD + undo + idempotent ledger
│   ├── auth.py                        # Telegram WebApp initData HMAC-SHA256 verification
│   ├── bot.py                         # Onboarding, commands, inline callbacks
│   ├── scheduler.py                   # 15s async loop: sessions, 5m gaps, tablets, snooze, care
│   ├── webapp_server.py               # aiohttp API + static Mini App host
│   └── main.py                        # Unified asyncio entrypoint
├── webapp/
│   ├── index.html                     # 4-tab eye-comfort Telegram Mini App
│   ├── styles.css                     # Comfort Dark default, Soft Light, Auto Telegram theme
│   └── app.js                         # Live timer, wake anchor preview, API client, haptics
├── worker/
│   ├── wrangler.toml                  # Cloudflare Worker proxy config (no secrets)
│   └── src/index.js                   # Permanent HTTPS proxy + authenticated KV tunnel update
├── deploy/
│   └── hana-drops.service.example     # systemd unit template using infisical run
├── tests/
│   ├── test_schedule_engine.py
│   ├── test_auth.py
│   ├── test_storage_and_scheduler.py
│   └── test_webapp_api.py
├── pyproject.toml
├── README.md
└── .gitignore
```

---

## 4. Database Schema (SQLite WAL)

- `users`: profile, `surgery_date`, `tz`, `default_start_min` (`540`), `span_min` (`720`), `drop_gap_min` (`5`), `step_gap_pings` (`1`), `theme_mode` (`comfort_dark`), `large_text` (`0`), `paused` (`0`), `onboarding_step`, timestamps.
- `user_med_overrides`: `(user_id, med_id)` PK — custom `duration_days`, `taken_offset` (mid-course joiners), `paused`, `custom_note`.
- `daily_anchors`: `(user_id, service_date)` PK — `start_min`, `span_min`, `source` (`default|manual|compressed|confirmed`).
- `dose_logs`: unique `(user_id, service_date, med_id, slot_index)` — `status` (`taken|skipped|snoozed`), `actual_ts`, `snooze_until_ts`.
- `pending_gap_pings`: `(user_id, service_date, session_key, next_med_id)` PK — `next_slot_index`, `due_ts`, `sent`.
- `sent_notifications`: `(user_id, service_date, event_key)` PK — `message_id`, `sent_at` (idempotent across restarts).
- `action_history`: lightweight LIFO stack enabling `/undo` for last dose or anchor shift.

---

## 5. Eye-Comfort UX Principles

- **Default palette (`Comfort Dark`):** Deep charcoal `#0F1419`, soft slate `#18212A`, muted off-white `#E6EDF3` (no blinding `#FFFFFF`), calm teal `#5EC2B7` for drops, warm amber `#E5B567` for tablets, gentle coral `#E07A7A` only for overdue/warnings.
- **Alternative modes:** `Soft Light` (warm cream `#F5F2EB`) and `Auto` (follows Telegram `themeParams`).
- **Ergonomics:** Base `16px` (`18px` in Large mode), minimum `52px` tap targets, subtle transitions (no flashing), Telegram `HapticFeedback`, 4 uncluttered tabs (**Today**, **Course**, **Care**, **Settings**).
- **Bot messages:** Short, scannable, 1 clear tap action row, inline buttons for every dose and late wake shift confirmation.

---

## 6. Verification Plan

- Automated `pytest -v` suite testing every schedule/taper boundary, `BIODEE 60K` weekly safety rule, lower bounds, late wake shift & midnight compression, 5-minute clinical ordering, `initData` HMAC security, SQLite persistence, restart idempotency, catch-up grouping, and multi-user API isolation.
- Live verification on `hyd2`: health endpoint via `https://hana-drops.byflow.workers.dev/health`, Telegram bot polling check (`getMe` / Menu Button), and systemd journal check (zero leaked secrets).
