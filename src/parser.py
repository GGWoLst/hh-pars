import asyncio
import logging
from datetime import UTC, datetime, timedelta
from html import escape

import httpx
from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.types import InlineKeyboardMarkup, LinkPreviewOptions
from sqlalchemy import case, func, literal, select
from sqlalchemy.orm import selectinload

from src.bot.keyboards import decision_kb, habr_query_params, preset_label, preset_query_text
from src.company import PRIVATE, CompanyChecker, company_key, is_private
from src.config import settings
from src.emoji import em, has_icons, plain_markup, strip_custom
from src.getmatch_client import GetmatchClient
from src.habr_client import HabrClient
from src.hh_client import HHClient
from src.reliability import assess
from src.sources import GETMATCH, HABR, HH, SOURCE_LABELS, TRUDVSEM, source_of
from src.storage.db import get_session
from src.storage.models import FoundVacancy, SearchPreset, VacancyDetails
from src.trudvsem_client import TrudvsemClient
from src.vacancy_card import render_card

logger = logging.getLogger(__name__)

# Одна и та же вакансия часто висит на нескольких площадках — под разными id.
# Повтор с другой площадки узнаём по названию и компании среди найденного за этот срок.
CROSS_SOURCE_WINDOW = timedelta(days=30)

# Сколько раз пробовать отправить сообщение, если Telegram просит подождать (flood control).
SEND_ATTEMPTS = 3


def format_vacancy(item: dict, preset: SearchPreset) -> str:
    """Текст сообщения о вакансии в HTML-разметке Telegram (отправлять через send_vacancy).

    item["company"] — сведения ЕГРЮЛ, если компанию успели проверить (см. src/company.py).
    """
    employer = (item.get("employer") or {}).get("name")
    signals = item.get("signals") or {}
    company = item.get("company")
    reliability = assess(
        name=item["name"],
        employer=employer,
        source=item["source"],
        salary_from=item.get("salary_from"),
        salary_to=item.get("salary_to"),
        has_salary=bool(item.get("salary")),
        signals=signals,
        experience=preset.experience,
        company=company,
    )
    label = preset_label(preset.profession, preset.stack, preset.experience, preset.area)
    return render_card(
        head=f"{em('🔎')} <b>{escape(label)}</b>",
        name=item["name"],
        employer=employer,
        salary=item.get("salary"),
        url=item["alternate_url"],
        source=item["source"],
        signals=signals,
        company=company,
        reliability=reliability,
    )


# Новая вакансия: как пришла с площадки (для текста) и запись в БД (её id — в кнопках).
NewVacancy = tuple[dict, FoundVacancy]


def vacancy_markup(preset: SearchPreset, record: FoundVacancy) -> InlineKeyboardMarkup | None:
    """Кнопки «Подтвердить / Отклонить» — только в чате владельца бота."""
    return decision_kb(record.id) if settings.is_owner(preset.user_id) else None


async def send_vacancy(
    bot: Bot,
    chat_id: int,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    preview_url: str | None = None,
    effect: str | None = None,
) -> bool:
    """Отправляет сообщение о вакансии; ошибки Telegram не прерывают проход.

    Flood control пережидаем и пробуем снова, остальное (бот заблокирован, сбой сети) —
    в лог. Возвращает, ушло ли сообщение. preview_url — чью ссылку показать превью:
    в сообщении их несколько (отзывы, история компании), а превью нужно у вакансии.
    effect — id полноэкранного эффекта сообщения (Telegram показывает их в личных чатах).

    Анимированные эмодзи, иконки кнопок и эффект зависят от Premium владельца бота; не
    принял их Telegram — сообщение уходит ещё раз обычными смайлами.
    """
    preview = LinkPreviewOptions(url=preview_url) if preview_url else None
    fancy = effect is not None or text != strip_custom(text) or has_icons(reply_markup)
    attempt = 0
    while attempt < SEND_ATTEMPTS:
        attempt += 1
        try:
            await bot.send_message(
                chat_id,
                text,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
                link_preview_options=preview,
                message_effect_id=effect,
            )
            return True
        except TelegramRetryAfter as exc:
            error: TelegramAPIError = exc
            if attempt < SEND_ATTEMPTS:
                await asyncio.sleep(exc.retry_after)
        except TelegramBadRequest as exc:
            error = exc
            if not fancy:
                break
            logger.warning("Telegram не принял анимированные эмодзи/эффект: %r", exc)
            text, reply_markup, effect = strip_custom(text), plain_markup(reply_markup), None
            fancy = False
            attempt -= 1  # повтор без украшений — не в счёт попыток
        except TelegramAPIError as exc:
            error = exc
            break

    logger.warning("Telegram: сообщение в чат %s не отправлено: %r", chat_id, error)
    return False


class VacancySources:
    """Клиенты всех площадок на один проход проверки."""

    def __init__(self) -> None:
        self.hh = HHClient()
        self.habr = HabrClient() if settings.habr_enabled else None
        self.trudvsem = TrudvsemClient() if settings.trudvsem_enabled else None
        self.getmatch = GetmatchClient() if settings.getmatch_enabled else None

    async def __aenter__(self) -> "VacancySources":
        return self

    async def __aexit__(self, *exc_info) -> None:
        for client in (self.hh, self.habr, self.trudvsem, self.getmatch):
            if client is not None:
                await client.close()

    def _searches(self, preset: SearchPreset):
        """(площадка, корутина поиска) для включённых площадок, где пресет искать можно."""
        yield (
            HH,
            self.hh.search_vacancies(
                text=preset_query_text(preset.profession, preset.stack),
                area=preset.area,
                experience=preset.experience,
            ),
        )
        if self.habr is not None:
            param_sets = habr_query_params(
                preset.profession, preset.stack, preset.experience, preset.area
            )
            if param_sets:
                yield HABR, self.habr.search_vacancies(param_sets)
        if self.trudvsem is not None:
            yield (
                TRUDVSEM,
                self.trudvsem.search_vacancies(preset.profession, preset.stack, preset.area),
            )
        if self.getmatch is not None:
            yield (
                GETMATCH,
                self.getmatch.search_vacancies(
                    preset.profession, preset.stack, preset.experience, preset.area
                ),
            )

    async def fetch(self, preset: SearchPreset) -> list[dict]:
        """Вакансии по пресету со всех площадок; сбой одной не мешает остальным."""
        items: list[dict] = []
        for source, search in self._searches(preset):
            try:
                items += (await search)["items"]
            except Exception as exc:
                _log_source_error(source, preset, exc)
        return items


def _log_source_error(source: str, preset: SearchPreset, exc: Exception) -> None:
    # Сетевые сбои и ответы 4xx/5xx — одной строкой; прочее — с трейсбеком: это уже
    # похоже на сломанный разбор (площадка поменяла вёрстку или формат ответа).
    logger.warning(
        "%s: пресет %s не проверен: %r",
        SOURCE_LABELS[source],
        preset.id,
        exc,
        exc_info=not isinstance(exc, httpx.HTTPError),
    )


def _dedup_key(name: str, employer: str | None) -> tuple[str, str] | None:
    if not employer:
        return None
    return " ".join(name.casefold().split()), " ".join(employer.casefold().split())


async def _sources_seen(session, preset_id: int) -> set[str]:
    """Площадки, с которых по пресету уже что-то находили (префикс id; без него — hh.ru)."""
    vacancy_id = FoundVacancy.vacancy_id
    source = case(
        (vacancy_id.contains(":"), func.split_part(vacancy_id, ":", 1)), else_=literal(HH)
    )
    found = await session.scalars(
        select(source).where(FoundVacancy.preset_id == preset_id).distinct()
    )
    return set(found)


async def _find_new_vacancies(
    session, sources: VacancySources, preset: SearchPreset, checker: CompanyChecker
) -> list[NewVacancy]:
    """Тянет вакансии по пресету, сохраняет новые и возвращает те, о которых надо сообщить."""
    items = await sources.fetch(preset)
    if not items:
        return []

    by_preset = FoundVacancy.preset_id == preset.id
    known_ids = set(
        await session.scalars(
            select(FoundVacancy.vacancy_id).where(
                by_preset, FoundVacancy.vacancy_id.in_([item["id"] for item in items])
            )
        )
    )

    sources_by_key: dict[tuple[str, str], set[str]] = {}
    recent = await session.execute(
        select(FoundVacancy.vacancy_id, FoundVacancy.name, FoundVacancy.employer).where(
            by_preset, FoundVacancy.found_at >= datetime.now(UTC) - CROSS_SOURCE_WINDOW
        )
    )
    for vacancy_id, name, employer in recent:
        key = _dedup_key(name, employer)
        if key is not None:
            sources_by_key.setdefault(key, set()).add(source_of(vacancy_id))

    # Пресет заведён до подключения площадки — её первую выдачу сохраняем молча (она
    # попадёт в Excel-отчёт), иначе на пользователя разом высыпется вся её лента.
    # У нового пресета истории нет — ему присылаем всё, как раньше.
    seen_sources = await _sources_seen(session, preset.id)
    silent: dict[str, int] = {}
    private = 0

    new_items = []
    for item in items:
        if item["id"] in known_ids:
            continue

        source = item["source"]
        employer = (item.get("employer") or {}).get("name")
        signals = item.get("signals") or {}
        inn = signals.get("inn")
        if is_private(employer, inn):
            private += 1  # частники — мимо: не сохраняем и не присылаем
            continue
        key = _dedup_key(item["name"], employer)
        seen_on = sources_by_key.setdefault(key, set()) if key is not None else set()
        if seen_on - {source}:
            continue  # эту вакансию уже прислали с другой площадки
        seen_on.add(source)
        known_ids.add(item["id"])

        # Первую выдачу новой площадки в ЕГРЮЛ не проверяем: запросов мало, они нужнее
        # вакансиям, которые уйдут в чат. Её проверят итоги дня.
        is_silent = bool(seen_sources) and source not in seen_sources
        company_id = company_key(employer, inn)
        company = await checker.check(
            session, company_id, employer=employer, inn=inn, lookup=not is_silent
        )
        if company is not None and company["status"] == PRIVATE:
            private += 1
            continue
        item["company"] = company

        record = FoundVacancy(
            preset_id=preset.id,
            vacancy_id=item["id"],
            name=item["name"],
            employer=employer,
            url=item["alternate_url"],
            details=VacancyDetails(
                salary=item.get("salary"),
                salary_from=item.get("salary_from"),
                salary_to=item.get("salary_to"),
                signals={**signals, "company_key": company_id},
            ),
        )
        session.add(record)
        if is_silent:
            silent[source] = silent.get(source, 0) + 1
            continue
        new_items.append((item, record))

    if private:
        logger.info("Пресет %s: %d вакансий от частных лиц и ИП пропущено", preset.id, private)
    for source, count in silent.items():
        logger.info(
            "%s: пресет %s — первая выдача площадки, %d вакансий сохранено без рассылки",
            SOURCE_LABELS[source],
            preset.id,
            count,
        )

    return new_items


async def check_new_vacancies_for_all_users(bot: Bot) -> None:
    """Планировщик: проходит по всем активным пресетам всех пользователей и рассылает новинки."""
    async with get_session() as session:
        presets = (
            await session.scalars(
                select(SearchPreset)
                .options(selectinload(SearchPreset.user))
                .where(SearchPreset.is_active.is_(True))
            )
        ).all()

        async with VacancySources() as sources, CompanyChecker() as checker:
            for preset in presets:
                # Сбой одного пресета (БД, неожиданный ответ площадки) — не повод
                # оставлять без проверки остальные. SAVEPOINT откатывает только этот
                # пресет; полный rollback сбросил бы и уже загруженные пресеты.
                try:
                    async with session.begin_nested():
                        new_items = await _find_new_vacancies(session, sources, preset, checker)
                except Exception:
                    logger.exception("Пресет %s не проверен", preset.id)
                    continue
                # Фиксируем найденное до рассылки и по каждому пресету: если проход
                # оборвётся дальше, повторно эти вакансии никому не придут.
                await session.commit()
                for item, record in new_items:
                    await send_vacancy(
                        bot,
                        preset.user.chat_id,
                        format_vacancy(item, preset),
                        reply_markup=vacancy_markup(preset, record),
                        preview_url=item["alternate_url"],
                    )

    logger.info("Проверка вакансий по всем пресетам завершена")


async def check_new_vacancies_for_user(
    user_id: int,
) -> list[tuple[SearchPreset, list[NewVacancy]]]:
    """Ручная проверка по кнопке: только активные пресеты конкретного пользователя."""
    async with get_session() as session:
        presets = (
            await session.scalars(
                select(SearchPreset).where(
                    SearchPreset.user_id == user_id, SearchPreset.is_active.is_(True)
                )
            )
        ).all()

        result: list[tuple[SearchPreset, list[NewVacancy]]] = []
        async with VacancySources() as sources, CompanyChecker() as checker:
            for preset in presets:
                new_items = await _find_new_vacancies(session, sources, preset, checker)
                result.append((preset, new_items))

        await session.commit()

    return result
