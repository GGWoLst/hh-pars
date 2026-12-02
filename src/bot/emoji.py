"""/emoji: владелец выбирает анимированные эмодзи и эффект для сообщений бота.

Работает, если у владельца бота Telegram Premium (Bot API 9.4). Выбор лежит в таблице
custom_emoji и загружается при старте (load_custom_emoji); подстановка — src/emoji.py.
"""

import logging

from aiogram import Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from src.bot.states import EmojiForm
from src.config import settings
from src.emoji import (
    DEFAULT_IDS,
    EFFECT_KEY,
    SLOTS,
    current,
    em,
    parse_setup,
    set_ids,
    strip_custom,
)
from src.storage.db import get_session
from src.storage.models import CustomEmoji

logger = logging.getLogger(__name__)

router = Router()
router.message.filter(lambda message: settings.is_owner(message.from_user.id))


async def load_custom_emoji() -> None:
    async with get_session() as session:
        rows = (await session.execute(select(CustomEmoji))).scalars().all()
    # Выбор владельца поверх встроенного набора.
    set_ids({**DEFAULT_IDS, **{row.emoji: row.custom_emoji_id for row in rows}})
    logger.info("Анимированные эмодзи: встроенных %d, своих %d", len(DEFAULT_IDS), len(rows))


def slots_text() -> str:
    ids = current()
    lines = ["<b>Анимированные эмодзи</b> (нужен Telegram Premium у владельца бота)", ""]
    for emoji, place in SLOTS.items():
        state = "анимированный" if emoji in ids else "обычный"
        lines.append(f"{em(emoji)} {place} — {state}")
    lines.append(f"Эффект у итогов дня — {'выбран' if EFFECT_KEY in ids else 'нет'}")
    lines += [
        "",
        "Пришлите одним сообщением анимированные эмодзи из своих наборов:",
        "• анимированный смайл, привязанный в наборе к 💰, заменит 💰 (и так для любого"
        " смайла из списка);",
        "• «💰 и сразу за ним любой анимированный» — заменит 💰 на него.",
        "Итоги дня с полноэкранным эффектом: отправьте это сообщение с эффектом"
        " (долгое нажатие на кнопку отправки).",
        "",
        "/emoji_reset — вернуть встроенный набор.",
    ]
    return "\n".join(lines)


async def _answer(message: Message, text: str, **kwargs) -> None:
    """Ответ с анимированными эмодзи; не принял Telegram — обычными."""
    try:
        await message.answer(text, parse_mode=ParseMode.HTML, **kwargs)
    except TelegramBadRequest as exc:
        logger.warning("Telegram не принял анимированные эмодзи/эффект: %r", exc)
        kwargs.pop("message_effect_id", None)
        await message.answer(strip_custom(text), parse_mode=ParseMode.HTML, **kwargs)


def _has_setup(message: Message) -> bool:
    entities = message.entities or message.caption_entities or []
    return bool(message.effect_id) or any(entity.type == "custom_emoji" for entity in entities)


@router.message(Command("emoji"))
async def emoji_start(message: Message, state: FSMContext) -> None:
    await state.set_state(EmojiForm.setup)
    await _answer(message, slots_text())


@router.message(Command("emoji_reset"))
async def emoji_reset(message: Message, state: FSMContext) -> None:
    async with get_session() as session:
        await session.execute(delete(CustomEmoji))
        await session.commit()
    set_ids(DEFAULT_IDS)
    await state.clear()
    await _answer(message, f"Вернул встроенный набор: {' '.join(em(key) for key in SLOTS)}")


# Без анимированных эмодзи и эффекта сообщение уходит дальше (кнопки меню работают).
@router.message(EmojiForm.setup, _has_setup)
async def emoji_setup(message: Message, state: FSMContext) -> None:
    found = parse_setup(
        message.text or message.caption or "", message.entities or message.caption_entities
    )
    if message.effect_id:
        found[EFFECT_KEY] = message.effect_id
    if not found:
        await message.answer(
            "Ни один анимированный эмодзи не подошёл к смайлам из списка. Поставьте перед"
            " ним обычный смайл, например «💰 <анимированный>», и пришлите ещё раз."
        )
        return
    async with get_session() as session:
        for key, value in found.items():
            statement = insert(CustomEmoji).values(emoji=key, custom_emoji_id=value)
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=[CustomEmoji.emoji], set_={"custom_emoji_id": value}
                )
            )
        await session.commit()
    set_ids({**current(), **found})
    await state.clear()

    saved = " ".join(em(key) for key in found if key != EFFECT_KEY)
    lines = ["Сохранил."]
    if saved:
        lines.append(f"Теперь так: {saved}")
    if EFFECT_KEY in found:
        lines.append("Этот эффект будет у итогов дня.")
    lines.append("/emoji — посмотреть всё, /emoji_reset — вернуть как было.")
    await _answer(message, "\n".join(lines), message_effect_id=found.get(EFFECT_KEY))
