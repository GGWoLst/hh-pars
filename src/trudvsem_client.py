"""«Работа России» (trudvsem.ru) — открытые данные госпортала вакансий.

API открытый, без ключа: opendata.trudvsem.ru/api/v1/vacancies. У каждой вакансии есть
ИНН/ОГРН работодателя — площадка сверяет компании с госреестром, поэтому её вакансии
надёжнее остальных. Поиск полнотекстовый и шумный, IT здесь немного: выдачу досеиваем
по названию (src/title_match.py).
"""

from datetime import UTC, datetime, timedelta

import httpx

from src.config import settings
from src.salary import format_rub
from src.sources import TRUDVSEM, TRUDVSEM_ID_PREFIX
from src.title_match import title_matches

TRUDVSEM_API_URL = "http://opendata.trudvsem.ru/api/v1/vacancies"
# Сколько последних дней изменений просматривать: опрос каждые полчаса, а площадка
# обновляет выгрузку не мгновенно — берём с запасом, повторы отсекает БД.
FRESH_WINDOW = timedelta(days=3)
# Поиск по всей России отвечает медленно (20 с не хватало) — страница поменьше, ждём дольше.
PAGE_LIMIT = 50
TIMEOUT_SECONDS = 45

# Код региона КЛАДР для пути /region/<код>; «Вся Россия» — без региона.
TRUDVSEM_REGIONS = {
    "1": "7700000000000",
    "2": "7800000000000",
}

# Что искать по профессии без стека и по стеку (полнотекстово, поэтому одно-два слова).
TRUDVSEM_PROFESSION_QUERY = {
    "backend": "backend",
    "frontend": "frontend",
    "fullstack": "fullstack",
    "mobile": "мобильных приложений",
    "data": "data scientist",
    "devops": "devops",
    "qa": "тестировщик",
    "analyst": "аналитик данных",
    "sysadmin": "системный администратор",
    "pm": "менеджер проектов",
}
TRUDVSEM_STACK_QUERY = {
    "python": "python",
    "java": "java",
    "js": "javascript",
    "go": "golang",
    "csharp": ".net",
    "php": "php",
    "cpp": "c++",
    "sql": "sql",
    "onec": "1С",
}


def trudvsem_query(profession: str, stack: str) -> str | None:
    """Поисковая строка по пресету; None — профессии нет в справочнике."""
    profession_query = TRUDVSEM_PROFESSION_QUERY.get(profession)
    if profession_query is None:
        return None
    stack_query = TRUDVSEM_STACK_QUERY.get(stack)
    if stack_query is None:
        return profession_query
    if profession == "backend":
        return stack_query
    return f"{profession_query} {stack_query}"


class TrudvsemClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        options: dict = {
            "headers": {"User-Agent": settings.hh_user_agent, "Accept": "application/json"},
            "timeout": TIMEOUT_SECONDS,
            "follow_redirects": True,
        }
        if transport is not None:
            options["transport"] = transport
        else:
            options["proxy"] = settings.hh_proxy_url or None
        self._client = httpx.AsyncClient(**options)

    async def search_vacancies(self, profession: str, stack: str, area: str) -> dict:
        text = trudvsem_query(profession, stack)
        if text is None:
            return {"items": []}

        region = TRUDVSEM_REGIONS.get(area)
        url = f"{TRUDVSEM_API_URL}/region/{region}" if region else TRUDVSEM_API_URL
        since = datetime.now(UTC) - FRESH_WINDOW
        params = {
            "text": text,
            "limit": PAGE_LIMIT,
            "modifiedFrom": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        response = await self._client.get(url, params=params)
        response.raise_for_status()
        vacancies = ((response.json() or {}).get("results") or {}).get("vacancies") or []

        items = []
        for wrapper in vacancies:
            item = parse_vacancy(wrapper.get("vacancy") or {})
            if item is not None and title_matches(item["name"], profession, stack):
                items.append(item)
        return {"items": items}

    async def close(self) -> None:
        await self._client.aclose()


def _positive(value) -> int | None:
    return int(value) if isinstance(value, int | float) and value > 0 else None


def parse_vacancy(raw: dict) -> dict | None:
    """Вакансия из ответа «Работы России» в том же виде, что отдаёт HHClient."""
    vacancy_id = raw.get("id")
    title = raw.get("job-name")
    url = raw.get("vac_url")
    if not vacancy_id or not title or not url:
        return None

    company = raw.get("company") or {}
    salary_from, salary_to = _positive(raw.get("salary_min")), _positive(raw.get("salary_max"))
    if salary_from and salary_to == salary_from and str(raw.get("salary", "")).startswith("от"):
        salary_to = None  # «от 100000» площадка отдаёт как min = max
    return {
        "id": f"{TRUDVSEM_ID_PREFIX}{vacancy_id}",
        "name": " ".join(title.split()),
        "employer": {"name": company.get("name")},
        "alternate_url": url,
        "salary": format_rub(salary_from, salary_to),
        "salary_from": salary_from,
        "salary_to": salary_to,
        "signals": {
            "registered": bool(company.get("ogrn") or company.get("inn")),
            "hr_agency": bool(company.get("hr-agency")),
            "inn": str(company["inn"]) if company.get("inn") else None,
        },
        "source": TRUDVSEM,
    }
