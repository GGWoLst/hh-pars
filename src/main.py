import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.fsm.storage.memory import MemoryStorage
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from src.bot.apply import router as apply_router
from src.bot.emoji import load_custom_emoji
from src.bot.emoji import router as emoji_router
from src.bot.handlers import router as handlers_router
from src.bot.presets import router as presets_router
from src.bot.report import router as report_router
from src.config import settings
from src.digest import send_daily_digest
from src.parser import check_new_vacancies_for_all_users
from src.storage.db import init_models

logging.basicConfig(level=settings.log_level)
logger = logging.getLogger(__name__)


async def main() -> None:
    if not settings.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN не задан в .env")

    await init_models()
    await load_custom_emoji()

    proxy_url = settings.telegram_proxy_url
    session = AiohttpSession(proxy=proxy_url) if proxy_url else None
    bot = Bot(token=settings.telegram_bot_token, session=session)
    dp = Dispatcher(storage=MemoryStorage())
    # Первым: его FSM-шаги (cookies, письмо) должны перехватить текст владельца.
    dp.include_router(apply_router)
    dp.include_router(emoji_router)
    dp.include_router(presets_router)
    dp.include_router(report_router)
    dp.include_router(handlers_router)

    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        check_new_vacancies_for_all_users,
        "interval",
        minutes=settings.parse_interval_minutes,
        args=[bot],
    )
    if settings.daily_digest_enabled:
        hour, minute = settings.daily_digest_at()
        scheduler.add_job(
            send_daily_digest,
            "cron",
            hour=hour,
            minute=minute,
            timezone=settings.daily_digest_timezone,
            args=[bot],
            # Бот перезапускался ровно в это время — догоняем, но не позже чем через час.
            misfire_grace_time=3600,
            coalesce=True,
        )
        logger.info(
            "Итоги дня: каждый день в %02d:%02d (%s)",
            hour,
            minute,
            settings.daily_digest_timezone,
        )
    scheduler.start()

    logger.info("Бот запущен")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
