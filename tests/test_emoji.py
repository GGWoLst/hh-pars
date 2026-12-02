import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage
from aiogram.types import MessageEntity

from src.bot.keyboards import decision_kb
from src.emoji import (
    DEFAULT_IDS,
    EFFECT_KEY,
    SLOTS,
    effect_id,
    em,
    has_icons,
    parse_setup,
    plain_markup,
    set_ids,
    strip_custom,
)
from src.parser import send_vacancy

METHOD = SendMessage(chat_id=1, text="test")


@pytest.fixture(autouse=True)
def no_custom_emoji():
    set_ids({})
    yield
    set_ids({})


def custom(offset: int, length: int, emoji_id: str) -> MessageEntity:
    return MessageEntity(
        type="custom_emoji", offset=offset, length=length, custom_emoji_id=emoji_id
    )


class FakeBot:
    def __init__(self, *errors: Exception) -> None:
        self.errors = list(errors)
        self.calls: list[dict] = []

    async def send_message(self, chat_id: int, text: str, **kwargs) -> None:
        self.calls.append({"chat_id": chat_id, "text": text, **kwargs})
        if self.errors:
            raise self.errors.pop(0)


def test_em_without_setup_is_plain_emoji() -> None:
    assert em("💰") == "💰"
    assert effect_id() is None


def test_em_with_setup_and_strip() -> None:
    set_ids({"💰": "111", "⚠️": "222", EFFECT_KEY: "999"})
    assert em("💰") == '<tg-emoji emoji-id="111">💰</tg-emoji>'
    # Вариационный селектор не мешает: ⚠️ и ⚠ — один смайл.
    assert em("⚠️") == '<tg-emoji emoji-id="222">⚠️</tg-emoji>'
    assert effect_id() == "999"
    html = f"{em('💰')} 100 000 ₽ · {em('⭐')} 4.1"
    assert strip_custom(html) == "💰 100 000 ₽ · ⭐ 4.1"


def test_parse_setup_by_alt_emoji_and_by_prefix() -> None:
    # «🛡» анимированный (alt 🛡); «💰🔥» — обычный 💰, за ним анимированный огонь;
    # «⭐ 😀» — через пробел; «⚠️» анимированный с вариационным селектором.
    text = "🛡\n💰🔥\n⭐ 😀\n⚠️"
    entities = [
        custom(0, 2, "1"),  # 🛡 — суррогатная пара, 2 единицы UTF-16
        custom(5, 2, "2"),  # 🔥 после «\n💰»
        custom(10, 2, "3"),  # 😀 после «\n⭐ »
        custom(13, 2, "4"),  # ⚠️
    ]
    assert parse_setup(text, entities) == {"🛡": "1", "💰": "2", "⭐": "3", "⚠": "4"}


def test_parse_setup_ignores_unknown_and_plain_entities() -> None:
    text = "😀 bold"
    entities = [custom(0, 2, "1"), MessageEntity(type="bold", offset=3, length=4)]
    assert parse_setup(text, entities) == {}
    assert parse_setup("💰", None) == {}


def test_buttons_get_icons_and_fall_back() -> None:
    assert not has_icons(decision_kb(7))
    set_ids({"✅": "5"})
    markup = decision_kb(7)
    approve, reject = markup.inline_keyboard[0]
    assert approve.text == "Подтвердить"
    assert approve.model_extra["icon_custom_emoji_id"] == "5"
    assert reject.text == "❌ Отклонить"
    assert has_icons(markup)

    plain = plain_markup(markup)
    assert not has_icons(plain)
    assert [b.text for b in plain.inline_keyboard[0]] == ["✅ Подтвердить", "❌ Отклонить"]
    assert plain.inline_keyboard[0][0].callback_data == "apply:7"


async def test_send_vacancy_resends_without_custom_emoji() -> None:
    set_ids({"💰": "111", "✅": "5"})
    bot = FakeBot(TelegramBadRequest(method=METHOD, message="Bad Request: ENTITY_INVALID"))
    text = f"{em('💰')} 100 000 ₽"
    assert await send_vacancy(bot, 1, text, decision_kb(3), effect="999")
    assert len(bot.calls) == 2
    retry = bot.calls[1]
    assert retry["text"] == "💰 100 000 ₽"
    assert retry["message_effect_id"] is None
    assert not has_icons(retry["reply_markup"])


async def test_send_vacancy_plain_bad_request_is_not_retried() -> None:
    bot = FakeBot(TelegramBadRequest(method=METHOD, message="Bad Request: chat not found"))
    assert not await send_vacancy(bot, 1, "просто текст")
    assert len(bot.calls) == 1


def test_default_ids_cover_slots_and_effect() -> None:
    assert set(DEFAULT_IDS) - {EFFECT_KEY} <= set(SLOTS)
    assert all(value.isdigit() for value in DEFAULT_IDS.values())
    set_ids(DEFAULT_IDS)
    assert em("⚠️").startswith('<tg-emoji emoji-id="5379748062124056162">')
    assert em("❌") == "❌"
    assert effect_id() == DEFAULT_IDS[EFFECT_KEY]
