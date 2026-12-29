# Hana Drops (`@Hana_Drops_Bot`)

A multi-user Telegram bot and eye-comfort **Telegram Mini App** for post-surgery **Advanced Surface Ablation / PRK** eye-drop and oral medication recovery tracking.

> **Not medical advice.** Schedules reflect the redacted prescription sheet in [`docs/prescription-ground-truth.md`](docs/prescription-ground-truth.md). Always follow your ophthalmologist's latest instructions.

## Key Features

- **Ground Truth Onboarding:** Displays the full 8-medication course and post-op precautions immediately on `/start`, then calculates your exact recovery day and end dates from your **actual surgery date** (mid-course joiners supported with already-taken tablet offsets).
- **Dynamic 12-Hour Wake-Up Scheduling:** Defaults to **09:00–21:00**. When your first morning drop is logged late (e.g., `10:30`), Hana asks before shifting today's 12-hour window to **`10:30–22:30`**, automatically resetting to `09:00–21:00` the next day. Late anchors crossing midnight offer 1-tap compression before midnight.
- **Clinical 5-Minute Drop Spacing:** Simultaneous eye drops are grouped into one session card in order (**`Vigamox` → `FLURISONE` *(shake well)* → `Nevanac` → `Cequa` → `Trehalube` *(last)***) with step-by-step **5-minute follow-up pings** after each `Done`.
- **Exact Tablet Remaining Counts:** Every tablet/capsule ping shows dose number and remaining count (including weekly **`BIODEE 60K Cap`** safety dosing: Days 1, 8, 15, 22 — never daily).
- **Eye-Comfort Mini App:** Low-glare `Comfort Dark` default theme (`Soft Light` and Telegram `Auto` options), large readable text, `52px+` tap targets, live 5-minute drop timer, wake anchor preview slider, full taper roadmap, and post-op milestone care cards.
- **Multi-User Isolation:** Open to friends via the bot link; each user's schedule and logs stay strictly isolated by Telegram `user_id`.

## Documentation

- [`docs/prescription-ground-truth.md`](docs/prescription-ground-truth.md) — Verbatim redacted medication schedule, safety flags, and post-op guidance.
- [`docs/implementation-plan.md`](docs/implementation-plan.md) — Architecture, schema, UX design, and deployment plan.

## Running Locally

Inject secrets dynamically via Infisical Vault (never commit `.env` files or tokens):

```bash
uv venv --python 3.12
uv pip install -e ".[dev]"
pytest -v

infisical run --env=prod -- uv run python -m hana_drops.main
```

### Environment Variables (Names Only)

| Variable | Required | Description |
| :--- | :---: | :--- |
| `Hana_Drops_Telegram_Bot_API_Token` | Yes | Telegram Bot API token (Infisical `prod`) |
| `WEBAPP_URL` | No | Public HTTPS Mini App URL (e.g., `https://hana-drops.byflow.workers.dev`) |
| `DB_PATH` | No | SQLite database path (default: `data/hana_drops.db`) |
| `HOST` / `PORT` | No | HTTP bind address/port (default: `127.0.0.1:8095`) |
| `DEFAULT_TZ` | No | Default timezone (default: `Asia/Kolkata`) |
