"""Unified MURTADD entry point supporting single-process and split-process modes.

Usage:
    python main.py --mode api   # FastAPI backend only
    python main.py --mode bot   # Discord bot only
    python main.py --mode all   # Single-process low-resource mode (bot + API)
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys

import uvicorn

from bot.main import create_bot
from core.config import get_settings
from core.logging import configure_logging
from dashboard.backend.main import create_app
from database.session import init_db_manager

logger = logging.getLogger("murtadd")


async def run_api_only() -> None:
    settings = get_settings()
    db_manager = init_db_manager(settings.database_url)
    app = create_app(settings=settings, db_manager=db_manager)
    config = uvicorn.Config(
        app=app,
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,
    )
    server = uvicorn.Server(config)
    try:
        await server.serve()
    finally:
        await db_manager.dispose()


async def run_bot_only() -> None:
    settings = get_settings()
    if not settings.has_bot_token:
        logger.error("DISCORD_BOT_TOKEN is not configured. Refusing to start bot mode.")
        sys.exit(2)

    db_manager = init_db_manager(settings.database_url)
    bot = create_bot(settings=settings, db_manager=db_manager)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    async def _shutdown_watcher() -> None:
        await stop_event.wait()
        logger.info("Shutdown signal received; closing Discord bot.")
        await bot.close()

    watcher = asyncio.create_task(_shutdown_watcher())
    try:
        await bot.start(settings.discord_bot_token.get_secret_value())
    finally:
        watcher.cancel()
        await db_manager.dispose()


async def run_combined() -> None:
    settings = get_settings()
    db_manager = init_db_manager(settings.database_url)
    app = create_app(settings=settings, db_manager=db_manager)
    bot = create_bot(settings=settings, db_manager=db_manager)
    app.state.bot = bot

    if not settings.has_bot_token:
        logger.warning("DISCORD_BOT_TOKEN not set; running API only inside combined mode.")
        config = uvicorn.Config(
            app=app, host=settings.api_host, port=settings.api_port, log_config=None
        )
        server = uvicorn.Server(config)
        try:
            await server.serve()
        finally:
            await db_manager.dispose()
        return

    config = uvicorn.Config(
        app=app, host=settings.api_host, port=settings.api_port, log_config=None
    )
    server = uvicorn.Server(config)

    api_task = asyncio.create_task(server.serve(), name="murtadd-api")
    bot_task = asyncio.create_task(
        bot.start(settings.discord_bot_token.get_secret_value()),
        name="murtadd-bot",
    )

    try:
        done, pending = await asyncio.wait(
            {api_task, bot_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in done:
            if exc := task.exception():
                raise exc
    finally:
        server.should_exit = True
        if not bot.is_closed():
            await bot.close()
        await asyncio.gather(api_task, bot_task, return_exceptions=True)
        await db_manager.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="MURTADD community bot and dashboard runner.")
    parser.add_argument(
        "--mode",
        choices=("all", "bot", "api"),
        default="all",
        help="Process mode: all (default), bot, or api.",
    )
    args = parser.parse_args()

    settings = get_settings()
    configure_logging(
        level=settings.log_level,
        log_format=settings.log_format,
        extra_secrets=(
            settings.discord_bot_token.get_secret_value(),
            settings.discord_client_secret.get_secret_value(),
            settings.secret_key.get_secret_value(),
            settings.ai_api_key.get_secret_value(),
        ),
    )

    if args.mode == "api":
        asyncio.run(run_api_only())
    elif args.mode == "bot":
        asyncio.run(run_bot_only())
    else:
        asyncio.run(run_combined())


if __name__ == "__main__":
    main()
