"""Runtime configuration loaded strictly from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BOT_TOKEN_ENV = "Hana_Drops_Telegram_Bot_API_Token"


@dataclass(frozen=True)
class Config:
    bot_token: str
    webapp_url: str
    db_path: Path
    host: str
    port: int
    default_tz: str
    scheduler_interval_sec: float = 15.0
    missed_grace_min: int = 45
    init_data_max_age_sec: int = 86400
    tunnel_reg_secret: str = ""
    worker_register_url: str = ""

    @classmethod
    def from_env(cls, *, require_token: bool = True) -> "Config":
        token = os.environ.get(BOT_TOKEN_ENV, "").strip()
        if require_token and not token:
            raise RuntimeError(
                f"Missing required environment variable: {BOT_TOKEN_ENV}. "
                "Inject it at runtime via Infisical Vault (env: prod)."
            )
        base_dir = Path(__file__).resolve().parent.parent
        db_raw = os.environ.get("DB_PATH", str(base_dir / "data" / "hana_drops.db")).strip()
        return cls(
            bot_token=token,
            webapp_url=os.environ.get("WEBAPP_URL", "").strip().rstrip("/"),
            db_path=Path(db_raw),
            host=os.environ.get("HOST", "127.0.0.1").strip(),
            port=int(os.environ.get("PORT", "8095")),
            default_tz=os.environ.get("DEFAULT_TZ", "Asia/Kolkata").strip() or "Asia/Kolkata",
            scheduler_interval_sec=float(os.environ.get("SCHEDULER_INTERVAL_SEC", "15")),
            missed_grace_min=int(os.environ.get("MISSED_GRACE_MIN", "45")),
            init_data_max_age_sec=int(os.environ.get("INIT_DATA_MAX_AGE_SEC", "86400")),
            tunnel_reg_secret=os.environ.get("TUNNEL_REG_SECRET", "").strip(),
            worker_register_url=os.environ.get("WORKER_REGISTER_URL", "").strip().rstrip("/"),
        )
