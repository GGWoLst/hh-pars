"""getmatch.ru — IT-вакансии, которые площадка публикует после проверки, почти всегда с вилкой.

JSON страницы /vacancies: GET /api/offers, 20 вакансий на страницу, свежие первыми.
Фильтры (сняты 02.12.2026 из JS сайта и проверены запросами):
  sp[] — специализации, по ИЛИ (справочник — /api/specializations);
  se[] — грейд, по ИЛИ: junior, middle, senior, lead, c_level;
  pa — период публикации: all, 30d, 7d, 3d, 1d;
  l — локация: moscow работает; слага для Петербурга не нашлось — его досеиваем сами.
Поиска по тексту нет: стек, которого нет среди специализаций, ищем в названии и навыках.
"""

import httpx

from src.config import settings
from src.salary import normalize_spaces
from src.sources import GETMATCH, GETMATCH_ID_PREFIX
from src.title_match import stack_matches

GETMATCH_BASE_URL = "https://getmatch.ru"
GETMATCH_OFFERS_URL = f"{GETMATCH_BASE_URL}/api/offers"

GETMATCH_SPECIALIZATIONS = {
    "backend": (
        "python",
        "golang",
        "java_scala",
        "c_sharp",
        "php",
        "c_cpp",
        "js_backend",
        "typescript",
        "ruby",
        "kotlin",
    ),
    "frontend": ("js_frontend",),
    "fullstack": ("fullstack",),
    "mobile": ("android", "ios", "cross_platform_flutter_react_native"),
    "data": ("data_science", "data_engineering"),
    "devops": ("dev_ops", "sre"),
    "qa": ("qa_auto", "qa_manual", "load_performance"),
    "analyst": ("data_analyst_bi", "product_analyst"),
    "sysadmin": ("system_administrator",),
    "pm": ("project_management", "product_management"),
}

# Для бэкенда стек сам — специализация getmatch: фильтр точнее поиска по названию.
GETMATCH_BACKEND_STACKS = {
    "python": ("python",),
    "java": ("java_scala",),
    "go": ("golang",),
    "csharp": ("c_sharp",),
    "php": ("php",),
    "cpp": ("c_cpp",),
    "js": ("js_backend", "typescript"),
    "onec": ("one_c",),
}

GETMATCH_GRADES = {
    "noExperience": ("junior",),
    "between1And3": ("junior", "middle"),
    "between3And6": ("middle", "senior"),
    "moreThan6": ("senior", "lead"),
}

SPB_CITY = "Санкт-Петербург"


def getmatch_query(
    profession: str, stack: str, experience: str | None, area: str
) -> tuple[list[tuple[str, str | int]], bool] | None:
    """Параметры запроса и нужно ли досеивать по стеку; None — профессии нет на getmatch."""
    specializations = GETMATCH_SPECIALIZATIONS.get(profession)
    if specializations is None:
        return None

    filter_by_stack = stack != "any"
    if profession == "backend" and stack in GETMATCH_BACKEND_STACKS:
        specializations = GETMATCH_BACKEND_STACKS[stack]
        filter_by_stack = False

    params: list[tuple[str, str | int]] = [("p", 1), ("pa", "7d")]
    params += [("sp", slug) for slug in specializations]
    params += [("se", grade) for grade in GETMATCH_GRADES.get(experience or "any", ())]
    if area == "1":
        params.append(("l", "moscow"))
    return params, filter_by_stack


class GetmatchClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        options: dict = {
            "headers": {"User-Agent": settings.hh_user_agent, "Accept": "application/json"},
            "timeout": 15,
            "follow_redirects": True,
        }
        if transport is not None:
            options["transport"] = transport
        else:
            options["proxy"] = settings.hh_proxy_url or None
        self._client = httpx.AsyncClient(**options)

    async def search_vacancies(
        self, profession: str, stack: str, experience: str | None, area: str
    ) -> dict:
        query = getmatch_query(profession, stack, experience, area)
        if query is None:
            return {"items": []}
        params, filter_by_stack = query

        response = await self._client.get(GETMATCH_OFFERS_URL, params=params)
        response.raise_for_status()

        items = []
        for raw in response.json().get("offers") or []:
            if not raw.get("is_active", True):
                continue
            if area == "2" and not _in_spb_or_remote(raw):
                continue
            if filter_by_stack and not stack_matches(_skills_text(raw), stack):
                continue
            item = parse_vacancy(raw)
            if item is not None:
                items.append(item)
        return {"items": items}

    async def close(self) -> None:
        await self._client.aclose()


def _skills_text(raw: dict) -> str:
    skills = [skill.get("name") or "" for skill in raw.get("skills_objects") or []]
    return " ".join([raw.get("position") or "", *skills])


def _in_spb_or_remote(raw: dict) -> bool:
    for location in raw.get("location_requirements") or []:
        if location.get("city") == SPB_CITY or location.get("format") == "remote":
            return True
    return False


def parse_vacancy(raw: dict) -> dict | None:
    """Вакансия из ответа getmatch в том же виде, что отдаёт HHClient."""
    offer_id = raw.get("id")
    title = raw.get("position")
    path = raw.get("url")
    if not offer_id or not title or not path:
        return None

    company = raw.get("company") or {}
    incognito = bool(raw.get("incognito_publication"))
    salary, salary_from, salary_to = None, None, None
    if not raw.get("salary_hidden"):
        salary = normalize_spaces(raw.get("salary_description") or "") or None
        if (raw.get("salary_currency") or "").upper() == "RUB":
            salary_from = raw.get("salary_display_from") or None
            salary_to = raw.get("salary_display_to") or None
    return {
        "id": f"{GETMATCH_ID_PREFIX}{offer_id}",
        "name": " ".join(title.split()),
        "employer": {"name": None if incognito else company.get("name")},
        "alternate_url": f"{GETMATCH_BASE_URL}{path}",
        "salary": salary,
        "salary_from": salary_from,
        "salary_to": salary_to,
        "signals": {
            "incognito": incognito,
            "company_page": bool(company.get("url")),
            "company_url": None if incognito else company.get("url"),
        },
        "source": GETMATCH,
    }
