from datetime import date

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import SendMessage

from src.config import settings
from src.parser import format_vacancy, send_vacancy, vacancy_markup
from src.storage.models import FoundVacancy, SearchPreset

PRESET = SearchPreset(profession="backend", stack="cpp", experience=None, area="1")
METHOD = SendMessage(chat_id=1, text="test")


class FakeBot:
    def __init__(self, *errors: Exception) -> None:
        self.errors = list(errors)
        self.calls: list[dict] = []

    async def send_message(self, chat_id: int, text: str, **kwargs) -> None:
        self.calls.append({"chat_id": chat_id, "text": text, **kwargs})
        if self.errors:
            raise self.errors.pop(0)


def test_format_vacancy_escapes_html_from_sites() -> None:
    item = {
        "id": "1",
        "name": "C++ <Senior> & Lead",
        "employer": {"name": "Рога & Копыта"},
        "alternate_url": "https://hh.ru/vacancy/1",
        "source": "hh",
    }
    lines = format_vacancy(item, PRESET).split("\n")
    assert lines[:4] == [
        "🔎 <b>Backend-разработчик · C++ · Любой опыт · Москва</b>",
        "C++ &lt;Senior&gt; &amp; Lead",
        "Рога &amp; Копыта",
        "🛡 30/100 ❌ подозрительная · ⭐ оценок нет",
    ]
    assert lines[4].startswith('📝 <a href="https://hh.ru/employers_list?query=')
    assert '&amp;areaId=113">отзывы сотрудников</a>' in lines[4]
    assert lines[-1] == "hh.ru: https://hh.ru/vacancy/1"


def test_format_vacancy_shows_rating_registry_and_links() -> None:
    item = {
        "id": "1",
        "name": "Python",
        "employer": {"name": "Флант"},
        "alternate_url": "https://hh.ru/vacancy/1",
        "salary": "от 200 000 ₽",
        "salary_from": 200000,
        "signals": {"verified": True, "employer_id": "5", "rating": 4.34, "reviews": 1234},
        "company": {"status": "found", "inn": "7723661439", "registered": date(2008, 5, 13)},
        "source": "hh",
    }
    text = format_vacancy(item, PRESET)
    assert "💰 от 200 000 ₽" in text
    assert "/100 ✅ надёжная · ⭐ 4.3 (1 234 отз.)" in text
    assert "🏛 ИНН 7723661439 · в ЕГРЮЛ с 2008 г." in text
    assert (
        '📝 <a href="https://hh.ru/employer/5">отзывы сотрудников</a> · '
        '<a href="https://checko.ru/search?query=7723661439">история компании</a>'
    ) in text


async def test_send_vacancy_uses_html_parse_mode() -> None:
    bot = FakeBot()
    assert await send_vacancy(bot, 42, "<b>x</b>") is True
    assert bot.calls == [
        {
            "chat_id": 42,
            "text": "<b>x</b>",
            "parse_mode": ParseMode.HTML,
            "reply_markup": None,
            "link_preview_options": None,
            "message_effect_id": None,
        }
    ]


async def test_send_vacancy_previews_the_vacancy_link() -> None:
    bot = FakeBot()
    await send_vacancy(bot, 42, "x", preview_url="https://hh.ru/vacancy/1")
    assert bot.calls[0]["link_preview_options"].url == "https://hh.ru/vacancy/1"


async def test_owner_gets_decision_buttons(monkeypatch) -> None:
    monkeypatch.setattr(settings, "owner_telegram_id", 42)
    record = FoundVacancy(id=7, preset_id=1, vacancy_id="1", name="x", url="u")
    owner_preset = SearchPreset(user_id=42, profession="qa", stack="any", area="1")
    other_preset = SearchPreset(user_id=43, profession="qa", stack="any", area="1")

    assert vacancy_markup(other_preset, record) is None
    markup = vacancy_markup(owner_preset, record)
    assert [b.callback_data for b in markup.inline_keyboard[0]] == ["apply:7", "reject:7"]

    bot = FakeBot()
    await send_vacancy(bot, 42, "text", reply_markup=markup)
    assert bot.calls[0]["reply_markup"] is markup


async def test_send_vacancy_waits_out_flood_control() -> None:
    bot = FakeBot(TelegramRetryAfter(METHOD, "Flood control exceeded", retry_after=0))
    assert await send_vacancy(bot, 42, "text") is True
    assert len(bot.calls) == 2


async def test_send_vacancy_gives_up_after_repeated_flood_control() -> None:
    flood = [TelegramRetryAfter(METHOD, "Flood control exceeded", retry_after=0)] * 3
    bot = FakeBot(*flood)
    assert await send_vacancy(bot, 42, "text") is False
    assert len(bot.calls) == 3


async def test_send_vacancy_does_not_raise_when_bot_is_blocked() -> None:
    bot = FakeBot(TelegramForbiddenError(METHOD, "bot was blocked by the user"))
    assert await send_vacancy(bot, 42, "text") is False
    assert len(bot.calls) == 1
