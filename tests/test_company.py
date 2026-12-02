from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy.dialects import postgresql

import src.company as company_module
from src.company import (
    AMBIGUOUS,
    FOUND,
    NOT_FOUND,
    PRIVATE,
    CompanyChecker,
    EgrulBlocked,
    EgrulClient,
    company_key,
    history_url,
    is_private,
    normalize_company,
    pick_company,
    reviews_url,
)
from src.reliability import assess, company_age, years_word
from src.sources import GETMATCH, HABR, HH
from src.storage.models import CompanyCheck

# Строки выдачи egrul.nalog.ru (сняты 02.12.2026, сокращены).
FLANT_ROWS = [
    {"c": 'АО "ФЛАНТ"', "i": "7723661439", "k": "ul", "o": "1087746640393", "r": "13.05.2008"},
    {"c": 'ООО "ФЛАНТ"', "i": "7751327429", "k": "ul", "r": "03.09.2024"},
    {"c": 'ООО "ФЛАНТ"', "i": "7706752277", "k": "ul", "r": "14.03.2011", "e": "10.12.2012"},
]
AITIMUS_ROWS = [
    {"c": 'ООО "АЙТИМУС"', "i": "3906404216", "k": "ul", "o": "1213900008", "r": "02.07.2021"},
    {"c": 'ООО "АЙТИМУС"', "i": "9715367356", "k": "ul", "r": "01.11.2019", "e": "15.12.2021"},
    {"c": 'ООО "АЙТИКУС"', "i": "3460056255", "k": "ul", "r": "12.02.2015"},
]
PERSON_ROWS = [
    {"c": "ГЛУШКОВА КСЕНИЯ ЕВГЕНЬЕВНА", "i": "860805638406", "k": "fl", "r": "02.02.2023"}
]


@pytest.mark.parametrize(
    ("employer", "inn", "expected"),
    [
        ("ИП Глушкова Ксения Евгеньевна", None, True),
        ("Глушкова Ксения Евгеньевна", None, True),
        ("Индивидуальный предприниматель Петров", None, True),
        ("Частное лицо", None, True),
        ("Самозанятый разработчик", None, True),
        ("ООО Айтимус", None, False),
        ("Красное & Белое, розничная сеть", None, False),
        ("Московский Кредитный Банк. ИТ-специалисты", None, False),
        ("Ипотечный центр", None, False),
        ('ООО "СЁРФ"', "3665812625", False),
        ("Кто-то", "860805638406", True),
        (None, None, False),
    ],
)
def test_is_private(employer, inn, expected) -> None:
    assert is_private(employer, inn) is expected


def test_normalize_company() -> None:
    assert normalize_company('ООО "МЕДРОКЕТ"') == "медрокет"
    assert normalize_company("Красное & Белое, розничная сеть") == "красное & белое"
    assert normalize_company("Северсталь. IT & Digital") == "северсталь"
    assert normalize_company('АССОЦИАЦИЯ "ЛИГА ЦИФРОВОЙ ЭКОНОМИКИ" ') == "лига цифровой экономики"
    assert normalize_company("ООО «Сёрф»") == "серф"


def test_company_key() -> None:
    assert company_key('ООО "СЁРФ"', "3665812625") == "inn:3665812625"
    assert company_key("ООО Айтимус", None) == "name:айтимус"
    assert company_key("ООО", None) is None
    assert company_key(None, None) is None


def test_pick_company_by_name() -> None:
    assert pick_company(FLANT_ROWS, name="Флант") == {"status": AMBIGUOUS, "candidates": 2}
    found = pick_company(AITIMUS_ROWS, name="ООО Айтимус")
    assert found["status"] == FOUND
    assert found["inn"] == "3906404216"
    assert found["registered"] == date(2021, 7, 2)
    assert found["closed"] is None
    assert pick_company(AITIMUS_ROWS, name="Рога и копыта") == {"status": NOT_FOUND}
    assert pick_company(PERSON_ROWS, name="Глушкова Ксения Евгеньевна")["status"] == PRIVATE


def test_pick_company_by_inn_keeps_liquidated() -> None:
    found = pick_company(FLANT_ROWS, inn="7706752277")
    assert found["status"] == FOUND
    assert found["closed"] == date(2012, 12, 10)


def test_links() -> None:
    assert reviews_url(HH, "X", {"employer_id": "5"}) == "https://hh.ru/employer/5"
    assert (
        reviews_url(HABR, "X", {"company_href": "/companies/acme"})
        == "https://career.habr.com/companies/acme"
    )
    assert reviews_url(GETMATCH, "Рога & Копыта", {}) == (
        "https://hh.ru/employers_list?query=%D0%A0%D0%BE%D0%B3%D0%B0%20%26%20"
        "%D0%9A%D0%BE%D0%BF%D1%8B%D1%82%D0%B0&areaId=113"
    )
    assert history_url("X", {"inn": "3665812625"}) == "https://checko.ru/search?query=3665812625"
    assert history_url(None, None) is None


def test_company_age_words() -> None:
    assert [years_word(n) for n in (1, 2, 5, 11, 21, 22, 112)] == [
        "год",
        "года",
        "лет",
        "лет",
        "год",
        "года",
        "лет",
    ]
    assert company_age(date(2008, 5, 13), today=date(2026, 12, 2)) == "18 лет"
    assert company_age(date(2026, 8, 1), today=date(2026, 12, 2)) == "4 мес."


def test_reliability_uses_registry() -> None:
    today = date(2026, 12, 2)
    base = {"name": "Python", "employer": "X", "source": GETMATCH, "signals": {}, "today": today}
    old = assess(**base, company={"status": FOUND, "registered": date(2008, 5, 13)})
    fresh = assess(**base, company={"status": FOUND, "registered": date(2026, 9, 1)})
    closed = assess(
        **base,
        company={"status": FOUND, "registered": date(2011, 3, 14), "closed": date(2012, 12, 10)},
    )
    plain = assess(**base)
    assert old.score == plain.score + 10
    assert "в ЕГРЮЛ с 2008 г. (18 лет)" in old.reasons
    assert fresh.score == plain.score - 15
    assert "компания зарегистрирована 3 мес. назад" in fresh.reasons
    assert closed.score == plain.score - 40
    assert "компания ликвидирована 10.12.2012" in closed.reasons

    # Совпадение по названию весит меньше и не штрафует: это может быть однофамилец.
    by_name = {"status": FOUND, "by": "name"}
    old_name = assess(**base, company={**by_name, "registered": date(2008, 5, 13)})
    fresh_name = assess(**base, company={**by_name, "registered": date(2026, 9, 1)})
    assert old_name.score == plain.score + 5
    assert "в ЕГРЮЛ с 2008 г. (18 лет), по названию" in old_name.reasons
    assert fresh_name.score == plain.score


async def test_egrul_client_search_and_captcha() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            query = request.content.decode()
            if "captcha" in query:
                return httpx.Response(200, json={"captchaRequired": True})
            return httpx.Response(200, json={"t": "tok", "captchaRequired": False})
        assert request.url.path == "/search-result/tok"
        return httpx.Response(200, json={"rows": AITIMUS_ROWS})

    client = EgrulClient(transport=httpx.MockTransport(handler))
    try:
        assert await client.search("айтимус") == AITIMUS_ROWS
        with pytest.raises(EgrulBlocked):
            await client.search("captcha")
        assert EgrulClient.blocked()
        with pytest.raises(EgrulBlocked):
            await client.search("айтимус")
    finally:
        EgrulClient._blocked_until = 0.0
        await client.close()


class FakeSession:
    def __init__(self, cached: CompanyCheck | None = None) -> None:
        self.cached = cached
        self.added: list = []

    async def scalar(self, statement):
        return self.cached

    async def execute(self, statement) -> None:
        # Кэш пишется upsert'ом: запоминаем значения из INSERT.
        self.added.append(statement.compile(dialect=postgresql.dialect()).params)


class FakeEgrul:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.queries: list[str] = []

    async def search(self, query: str) -> list[dict]:
        self.queries.append(query)
        return self.rows

    async def close(self) -> None:
        pass


async def test_checker_looks_up_once_and_respects_budget(monkeypatch) -> None:
    monkeypatch.setattr(company_module, "LOOKUP_INTERVAL_SECONDS", 0)
    egrul = FakeEgrul(AITIMUS_ROWS)
    checker = CompanyChecker(budget=1, egrul=egrul)
    session = FakeSession()

    found = await checker.check(session, "name:айтимус", employer="ООО Айтимус")
    assert found["status"] == FOUND and found["inn"] == "3906404216"
    assert egrul.queries == ["айтимус"]
    assert session.added[0]["key"] == "name:айтимус"
    assert session.added[0]["inn"] == "3906404216"

    # бюджет кончился — без запроса, сведений нет
    assert await checker.check(FakeSession(), "name:другая", employer="Другая") is None
    assert len(egrul.queries) == 1


async def test_checker_uses_fresh_cache_and_skips_lookup_when_asked() -> None:
    egrul = FakeEgrul([])
    checker = CompanyChecker(egrul=egrul)
    cached = CompanyCheck(
        key="inn:1", status=FOUND, inn="1", candidates=1, checked_at=datetime.now(UTC)
    )
    assert (await checker.check(FakeSession(cached), "inn:1", employer=None, inn="1"))["inn"] == "1"

    stale = CompanyCheck(
        key="inn:2",
        status=NOT_FOUND,
        candidates=0,
        checked_at=datetime.now(UTC) - timedelta(days=30),
    )
    result = await checker.check(FakeSession(stale), "inn:2", employer=None, inn="2", lookup=False)
    assert result["status"] == NOT_FOUND
    assert egrul.queries == []
