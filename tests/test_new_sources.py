import httpx
from bs4 import BeautifulSoup

from src.bot.keyboards import PROFESSIONS, STACKS
from src.getmatch_client import GETMATCH_OFFERS_URL, GetmatchClient, getmatch_query
from src.getmatch_client import parse_vacancy as parse_getmatch
from src.hh_client import HHClient
from src.salary import format_rub, parse_rub
from src.sources import GETMATCH, HABR, HH, TRUDVSEM, source_of
from src.title_match import title_matches
from src.trudvsem_client import TRUDVSEM_API_URL, TrudvsemClient, trudvsem_query
from src.trudvsem_client import parse_vacancy as parse_trudvsem

# Сокращённая вакансия из opendata.trudvsem.ru (снята 02.12.2026).
TRUDVSEM_RAW = {
    "id": "107a2698-e71b-11f1-ba9d-976d66553d64",
    "company": {
        "hr-agency": False,
        "inn": "3665812625",
        "name": 'ООО "СЁРФ"',
        "ogrn": "1203600039686",
    },
    "salary": "от 100000",
    "salary_min": 100000,
    "salary_max": 100000,
    "job-name": "Программист  Python",
    "vac_url": "https://trudvsem.ru/vacancy/card/1203600039686/107a2698",
}

# Сокращённая вакансия из getmatch.ru/api/offers (снята 02.12.2026).
GETMATCH_RAW = {
    "id": 37230,
    "is_active": True,
    "position": "Backend-разработчик",
    "url": "/vacancies/37230-backend",
    "company": {"name": "Флант", "url": "/companies/pblePmQA-flant"},
    "incognito_publication": False,
    "salary_hidden": False,
    "salary_display_from": 100000,
    "salary_display_to": 200000,
    "salary_currency": "RUB",
    "salary_description": "100 000 —‍ 200 000 ₽/‍мес на руки",
    "skills_objects": [{"name": "Python", "slug": "python"}],
    "location_requirements": [{"city": "Москва", "format": "hybrid"}],
}


def test_source_of_every_prefix() -> None:
    assert source_of("123") == HH
    assert source_of("habr:1") == HABR
    assert source_of("trudvsem:107a2698-e71b") == TRUDVSEM
    assert source_of("getmatch:37230") == GETMATCH
    assert source_of("unknown:1") == HH


def test_parse_rub() -> None:
    assert parse_rub("Опыт 1-3 года от 150 000 ₽ за месяц") == (150000, None)
    assert parse_rub("100 000 – 180 000 ₽ на руки") == (100000, 180000)
    assert parse_rub("до 90\xa0000 ₽") == (None, 90000)
    assert parse_rub("Python 3 года опыта") == (None, None)
    assert format_rub(100000, 180000) == "100 000 – 180 000 ₽"
    assert format_rub(150000, None) == "от 150 000 ₽"
    assert format_rub(None, 90000) == "до 90 000 ₽"
    assert format_rub(None, None) is None


def test_title_matches() -> None:
    assert title_matches("Программист Python", "backend", "python")
    assert not title_matches("Программист Java", "backend", "python")
    assert not title_matches("Frontend (JavaScript)", "backend", "java")
    assert title_matches("QA Automation Engineer (Python)", "qa", "python")
    assert not title_matches("Программист Python", "qa", "python")
    assert title_matches("Программист 1С", "backend", "onec")
    assert title_matches("Go-разработчик", "backend", "go")
    assert not title_matches("Google Ads специалист", "backend", "go")
    assert title_matches("Системный администратор Linux", "sysadmin", "any")


def test_trudvsem_query() -> None:
    assert trudvsem_query("backend", "python") == "python"
    assert trudvsem_query("qa", "python") == "тестировщик python"
    assert trudvsem_query("devops", "any") == "devops"
    assert trudvsem_query("unknown", "python") is None
    for profession in PROFESSIONS:
        for stack in STACKS:
            assert trudvsem_query(profession, stack), (profession, stack)


def test_parse_trudvsem() -> None:
    item = parse_trudvsem(TRUDVSEM_RAW)
    assert item == {
        "id": "trudvsem:107a2698-e71b-11f1-ba9d-976d66553d64",
        "name": "Программист Python",
        "employer": {"name": 'ООО "СЁРФ"'},
        "alternate_url": "https://trudvsem.ru/vacancy/card/1203600039686/107a2698",
        "salary": "от 100 000 ₽",
        "salary_from": 100000,
        "salary_to": None,
        "signals": {"registered": True, "hr_agency": False, "inn": "3665812625"},
        "source": TRUDVSEM,
    }
    assert parse_trudvsem({"id": "x", "job-name": "без ссылки"}) is None


async def test_trudvsem_search_filters_titles_and_uses_region() -> None:
    requests: list[httpx.Request] = []
    other = {**TRUDVSEM_RAW, "id": "2", "job-name": "Водитель погрузчика"}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        vacancies = [{"vacancy": TRUDVSEM_RAW}, {"vacancy": other}]
        return httpx.Response(200, json={"results": {"vacancies": vacancies}})

    client = TrudvsemClient(transport=httpx.MockTransport(handler))
    try:
        data = await client.search_vacancies("backend", "python", "1")
    finally:
        await client.close()

    assert [item["name"] for item in data["items"]] == ["Программист Python"]
    url = requests[0].url
    assert str(url).startswith(f"{TRUDVSEM_API_URL}/region/7700000000000")
    assert url.params["text"] == "python"
    assert "modifiedFrom" in url.params


async def test_trudvsem_empty_answer() -> None:
    client = TrudvsemClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    try:
        assert await client.search_vacancies("qa", "any", "113") == {"items": []}
    finally:
        await client.close()


def test_getmatch_query() -> None:
    params, by_stack = getmatch_query("backend", "python", "between3And6", "1")
    assert params == [
        ("p", 1),
        ("pa", "7d"),
        ("sp", "python"),
        ("se", "middle"),
        ("se", "senior"),
        ("l", "moscow"),
    ]
    assert by_stack is False

    params, by_stack = getmatch_query("qa", "python", None, "113")
    assert [v for k, v in params if k == "sp"] == ["qa_auto", "qa_manual", "load_performance"]
    assert by_stack is True
    assert getmatch_query("unknown", "any", None, "1") is None
    for profession in PROFESSIONS:
        assert getmatch_query(profession, "any", None, "113") is not None


def test_parse_getmatch() -> None:
    item = parse_getmatch(GETMATCH_RAW)
    assert item["id"] == "getmatch:37230"
    assert item["alternate_url"] == "https://getmatch.ru/vacancies/37230-backend"
    assert item["salary"] == "100 000 — 200 000 ₽/мес на руки"
    assert (item["salary_from"], item["salary_to"]) == (100000, 200000)
    assert item["signals"] == {
        "incognito": False,
        "company_page": True,
        "company_url": "/companies/pblePmQA-flant",
    }

    hidden = parse_getmatch({**GETMATCH_RAW, "incognito_publication": True, "salary_hidden": True})
    assert hidden["employer"] == {"name": None}
    assert hidden["salary"] is None and hidden["salary_from"] is None


async def test_getmatch_search_filters_stack_and_spb() -> None:
    requests: list[httpx.Request] = []
    java = {**GETMATCH_RAW, "id": 2, "position": "QA", "skills_objects": [{"name": "Java"}]}
    spb = {
        **GETMATCH_RAW,
        "id": 3,
        "position": "QA Python",
        "location_requirements": [{"city": "Санкт-Петербург", "format": "office"}],
    }
    remote = {
        **GETMATCH_RAW,
        "id": 4,
        "position": "AQA",
        "location_requirements": [{"city": "Москва", "format": "remote"}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"offers": [GETMATCH_RAW, java, spb, remote]})

    client = GetmatchClient(transport=httpx.MockTransport(handler))
    try:
        data = await client.search_vacancies("qa", "python", None, "2")
    finally:
        await client.close()

    # Москва-гибрид отсеяна по городу, Java — по стеку; удалёнка с Python в навыках проходит.
    assert [item["id"] for item in data["items"]] == ["getmatch:3", "getmatch:4"]
    assert str(requests[0].url).startswith(GETMATCH_OFFERS_URL)
    assert "l" not in requests[0].url.params


HH_CARD = """
<div data-qa="vacancy-serp__vacancy">
  <a data-qa="serp-item__title" href="https://hh.ru/vacancy/123?from=serp">
    <span data-qa="serp-item__title-text">Python-разработчик</span></a>
  <span>от <span>150 000</span> <data>₽</data> за месяц</span>
  <data data-qa="vacancy-serp__vacancy-work-experience-between1And3">Опыт 1-3 года</data>
  <a data-qa="trusted-employer-link" href="https://feedback.hh.ru/article/details/id/5951"></a>
  <a data-qa="vacancy-serp__vacancy-employer" href="/employer/1035394?hhtmFrom=list">
    <span data-qa="vacancy-serp__vacancy-employer-text">Рога &amp; Копыта</span></a>
  <div data-qa="company-review-rating"><span data-qa="company-review-rating-value">4,3</span>
    <span data-qa="company-review-rating-reviews-count">1 234 отзыва</span></div>
  <a data-qa="vacancy-serp__vacancy_hrbrand vacancy-serp__vacancy_hrbrand_winners"></a>
</div>
"""


def test_hh_card_salary_and_signals() -> None:
    card = BeautifulSoup(HH_CARD, "lxml").select_one('[data-qa="vacancy-serp__vacancy"]')
    item = HHClient._parse_card(None, card)
    assert item["id"] == "123"
    assert item["employer"] == {"name": "Рога & Копыта"}
    assert item["salary"] == "от 150 000 ₽"
    assert (item["salary_from"], item["salary_to"]) == (150000, None)
    assert item["signals"] == {
        "verified": True,
        "employer_id": "1035394",
        "hr_brand": True,
        "hh_rating": False,
        "remote": False,
        "rating": 4.3,
        "reviews": 1234,
        "experience": "between1And3",
    }
