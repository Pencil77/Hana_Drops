"""Unified asyncio entrypoint running Bot polling, scheduler loop, and Mini App server."""

from __future__ import annotations

import asyncio
import logging
import signal

from aiohttp import web

from .bot import build_application, configure_bot_metadata
from .config import Config
from .scheduler import scheduler_loop
from .storage import Storage
from .webapp_server import create_web_app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# Prevent httpx from logging full Telegram Bot API request URLs containing the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

log = logging.getLogger(__name__)


async def run() -> None:
    config = Config.from_env(require_token=True)
    storage = Storage(config.db_path)

    tg_app = build_application(config, storage)
    web_app = create_web_app(config, storage)
    runner = web.AppRunner(web_app)

    await runner.setup()
    site = web.TCPSite(runner, config.host, config.port)
    await site.start()
    log.info("Mini App & API listening on http://%s:%d", config.host, config.port)

    await tg_app.initialize()
    await tg_app.start()
    await configure_bot_metadata(tg_app, config.webapp_url)
    assert tg_app.updater is not None
    await tg_app.updater.start_polling(drop_pending_updates=False)
    log.info("Hana Drops Telegram bot polling started.")

    sched_task = asyncio.create_task(
        scheduler_loop(
            tg_app.bot,
            storage,
            interval_sec=config.scheduler_interval_sec,
            missed_grace_min=config.missed_grace_min,
            webapp_url=config.webapp_url,
        )
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    await stop_event.wait()
    log.info("Shutting down Hana Drops...")
    sched_task.cancel()
    try:
        await sched_task
    except asyncio.CancelledError:
        pass
    await tg_app.updater.stop()
    await tg_app.stop()
    await tg_app.shutdown()
    await runner.cleanup()
    storage.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
