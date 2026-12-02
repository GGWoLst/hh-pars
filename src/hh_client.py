import re

import httpx
from bs4 import BeautifulSoup, Tag

from src.config import settings
from src.salary import format_rub, normalize_spaces, parse_rub
from src.sources import HH

HH_SEARCH_URL = "https://hh.ru/search/vacancy"

# api.hh.ru отдаёт 403 на анонимные запросы с датацентровых IP, а получить
# доступ для физлица на практике не выходит — поэтому парсим HTML-страницу
# поиска вместо JSON API.
_VACANCY_ID_RE = re.compile(r"/vacancy/(\d+)")
_EMPLOYER_ID_RE = re.compile(r"/employer/(\d+)")
_EXPERIENCE_QA = "vacancy-serp__vacancy-work-experience-"


class HHClient:
    """Клиент к hh.ru, парсящий обычную страницу поиска вакансий."""

    def __init__(self) -> None:
        headers = {
            "User-Agent": settings.hh_user_agent,
            "Accept-Language": "ru-RU,ru;q=0.9",
        }
        self._client = httpx.AsyncClient(
            headers=headers,
            timeout=15,
            follow_redirects=True,
            proxy=settings.hh_proxy_url or None,
        )

    async def search_vacancies(
        self,
        text: str = "",
        area: str = "",
        experience: str | None = None,
        page: int = 0,
    ) -> dict:
        params = {
            "text": text or settings.hh_search_text,
            "search_field": "name",
            "area": area or settings.hh_search_area,
            "page": page,
        }
        if experience:
            params["experience"] = experience
        response = await self._client.get(HH_SEARCH_URL, params=params)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "lxml")
        items = []
        for card in soup.select('[data-qa="vacancy-serp__vacancy"]'):
            item = self._parse_card(card)
            if item is not None:
                items.append(item)

        return {"items": items}

    def _parse_card(self, card: Tag) -> dict | None:
        title_link = card.select_one('[data-qa="serp-item__title"]')
        href = title_link.get("href") if title_link else None
        match = _VACANCY_ID_RE.search(href) if href else None
        if title_link is None or match is None:
            return None

        vacancy_id = match.group(1)
        employer_el = card.select_one('[data-qa="vacancy-serp__vacancy-employer-text"]')
        employer_name = " ".join(employer_el.stripped_strings) if employer_el else None
        salary_from, salary_to = parse_rub(" ".join(card.stripped_strings))

        return {
            "id": vacancy_id,
            "name": " ".join(title_link.stripped_strings),
            "employer": {"name": employer_name},
            "alternate_url": f"https://hh.ru/vacancy/{vacancy_id}",
            "salary": format_rub(salary_from, salary_to),
            "salary_from": salary_from,
            "salary_to": salary_to,
            "signals": _card_signals(card),
            "source": HH,
        }

    async def close(self) -> None:
        await self._client.aclose()


def _card_signals(card: Tag) -> dict:
    """Что карточка поиска говорит о работодателе — для оценки надёжности вакансии."""
    employer_link = card.select_one('a[href*="/employer/"]')
    employer_id = _EMPLOYER_ID_RE.search(employer_link["href"]) if employer_link else None
    rating_el = card.select_one('[data-qa="company-review-rating-value"]')
    reviews_el = card.select_one('[data-qa="company-review-rating-reviews-count"]')
    experience_el = card.select_one(f'[data-qa^="{_EXPERIENCE_QA}"]')

    signals = {
        "verified": card.select_one('[data-qa="trusted-employer-link"]') is not None,
        "employer_id": employer_id.group(1) if employer_id else None,
        "hr_brand": card.select_one('[data-qa~="vacancy-serp__vacancy_hrbrand"]') is not None,
        "hh_rating": card.select_one('[data-qa="vacancy-serp__vacancy_employer-hh-rating"]')
        is not None,
        "remote": card.select_one('[data-qa="vacancy-label-work-schedule-remote"]') is not None,
    }
    if rating_el is not None:
        try:
            signals["rating"] = float(rating_el.get_text(strip=True).replace(",", "."))
        except ValueError:
            pass
    if reviews_el is not None:
        digits = re.sub(r"\D", "", normalize_spaces(reviews_el.get_text()))
        if digits:
            signals["reviews"] = int(digits)
    if experience_el is not None:
        signals["experience"] = experience_el["data-qa"].removeprefix(_EXPERIENCE_QA)
    return signals
