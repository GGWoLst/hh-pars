"""Итоги дня: топ-3 вакансии, которые стоит посмотреть, и Excel со всем найденным за сутки.

Планировщик зовёт send_daily_digest раз в день (DAILY_DIGEST_TIME, по умолчанию 23:00 МСК);
вручную — команда /digest.
"""

import logging
from collections import Counter
from datetime import UTC, datetime, timedelta
from html import escape

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile
from sqlalchemy import select

from src.bot.keyboards import preset_label
from src.company import CompanyChecker
from src.emoji import effect_id, em
from src.excel_report import MSK, ReportRow, build_workbook, load_rows, make_row
from src.parser import send_vacancy, vacancy_markup
from src.reliability import CHECK, LEVEL_ICONS, LEVEL_TEXT, RELIABLE, SUSPICIOUS
from src.sources import SOURCE_LABELS
from src.storage.db import get_session
from src.storage.models import SearchPreset, User
from src.vacancy_card import render_card

logger = logging.getLogger(__name__)

DIGEST_WINDOW = timedelta(days=1)
TOP_SIZE = 3
MEDALS = ("🥇", "🥈", "🥉")
# Запросов в ЕГРЮЛ на все итоги дня: дозаполняем компании, до которых не дошли проходы.
DIGEST_LOOKUPS = 10
# Зарплата поднимает вакансию в топе, но не перевешивает надёжность: +1 за каждые
# 20 000 ₽ верхней границы, не больше +15 (300 000 ₽ и выше).
SALARY_STEP = 20_000
SALARY_BONUS_CAP = 15


def unique_rows(rows: list[ReportRow]) -> list[ReportRow]:
    """Одна строка на вакансию: её могли найти сразу несколько пресетов пользователя."""
    seen: set[str] = set()
    result = []
    for row in rows:
        if row.vacancy.vacancy_id not in seen:
            seen.add(row.vacancy.vacancy_id)
            result.append(row)
    return result


def rank(row: ReportRow) -> tuple[int, datetime]:
    bonus = min(row.top_salary // SALARY_STEP, SALARY_BONUS_CAP)
    return row.reliability.score + bonus, row.vacancy.found_at


def pick_top(rows: list[ReportRow], size: int = TOP_SIZE) -> list[ReportRow]:
    """Лучшие ещё не разобранные вакансии; подозрительные в топ не попадают."""
    candidates = [
        row for row in rows if row.decision is None and row.reliability.level != SUSPICIOUS
    ]
    return sorted(candidates, key=rank, reverse=True)[:size]


def format_header(rows: list[ReportRow], top: list[ReportRow], day: datetime) -> str:
    lines = [f"{em('🌙')} <b>Итоги дня · {day:%d.%m}</b>"]
    if not rows:
        lines.append("За сутки новых вакансий по твоим пресетам не нашлось.")
        return "\n".join(lines)

    by_source = Counter(row.source for row in rows)
    sources = ", ".join(
        f"{SOURCE_LABELS[source]} {count}" for source, count in by_source.most_common()
    )
    levels = Counter(row.reliability.level for row in rows)
    lines.append(f"За сутки найдено: {len(rows)} ({sources})")
    lines.append(
        " · ".join(
            f"{em(LEVEL_ICONS[level])} {LEVEL_TEXT[level]}: {levels.get(level, 0)}"
            for level in (RELIABLE, CHECK, SUSPICIOUS)
        )
    )
    lines.append("")
    if top:
        lines.append(f"<b>Топ-{len(top)} — посмотреть в первую очередь:</b>")
    else:
        lines.append("Смотреть в первую очередь нечего: всё разобрано или подозрительно.")
    lines.append("Все вакансии с проверкой надёжности — в файле ниже.")
    return "\n".join(lines)


def format_top_item(place: int, row: ReportRow) -> str:
    preset = row.preset
    medal = MEDALS[place] if place < len(MEDALS) else "•"
    label = preset_label(preset.profession, preset.stack, preset.experience, preset.area)
    return render_card(
        head=f"{em(medal)} <b>{escape(label)}</b>",
        name=row.vacancy.name,
        employer=row.vacancy.employer,
        salary=row.salary,
        url=row.vacancy.url,
        source=row.source,
        signals=row.signals,
        company=row.company,
        reliability=row.reliability,
        reasons=True,
    )


async def check_companies(
    session, rows: list[ReportRow], checker: CompanyChecker
) -> list[ReportRow]:
    """Дозапрашивает ЕГРЮЛ по ещё не проверенным компаниям — сначала у лучших вакансий.

    Возвращает строки с обновлённой надёжностью, без частников.
    """
    known: dict[str, dict | None] = {}
    result = []
    for row in sorted(rows, key=rank, reverse=True):
        key = row.company_key
        if row.company is None and key:
            if key not in known:
                known[key] = await checker.check(
                    session, key, employer=row.vacancy.employer, inn=row.signals.get("inn")
                )
            if known[key] is not None:
                row = make_row(row.vacancy, row.preset, row.decision, row.details, known[key])
        if not row.is_private:
            result.append(row)
    return result


async def send_digest(
    bot: Bot, user_id: int, chat_id: int, checker: CompanyChecker | None = None
) -> None:
    now = datetime.now(UTC)
    async with get_session() as session:
        rows = unique_rows(await load_rows(session, user_id, now - DIGEST_WINDOW))
        if checker is not None:
            rows = await check_companies(session, rows, checker)
            await session.commit()

    top = pick_top(rows)
    day = now.astimezone(MSK)
    # Полноэкранный эффект (только личные чаты) — если владелец выбрал его в /emoji.
    effect = effect_id() if rows and chat_id > 0 else None
    if not await send_vacancy(bot, chat_id, format_header(rows, top, day), effect=effect):
        return  # чат недоступен (бот заблокирован и т.п.) — дальше не пробуем
    for place, row in enumerate(top):
        await send_vacancy(
            bot,
            chat_id,
            format_top_item(place, row),
            reply_markup=vacancy_markup(row.preset, row.vacancy),
            preview_url=row.vacancy.url,
        )
    if not rows:
        return

    ordered = sorted(
        rows, key=lambda row: (row.reliability.score, row.vacancy.found_at), reverse=True
    )
    document = BufferedInputFile(build_workbook(ordered), filename=f"vacancies_{day:%Y%m%d}.xlsx")
    try:
        await bot.send_document(
            chat_id, document, caption=f"Все вакансии за сутки ({len(rows)}) с проверкой надёжности"
        )
    except TelegramAPIError as exc:
        logger.warning("Итоги дня: файл в чат %s не отправлен: %r", chat_id, exc)


async def send_daily_digest(bot: Bot) -> None:
    """Планировщик: итоги дня всем, у кого есть активные пресеты."""
    async with get_session() as session:
        users = (
            await session.scalars(
                select(User).where(
                    User.id.in_(
                        select(SearchPreset.user_id).where(SearchPreset.is_active.is_(True))
                    )
                )
            )
        ).all()

    async with CompanyChecker(budget=DIGEST_LOOKUPS) as checker:
        for user in users:
            try:
                await send_digest(bot, user.id, user.chat_id, checker)
            except Exception:
                logger.exception("Итоги дня для пользователя %s не собраны", user.id)

    logger.info("Итоги дня разосланы: %d пользователей", len(users))
