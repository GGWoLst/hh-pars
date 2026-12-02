"""Проверка работодателя: частник ли он и что о нём говорит ЕГРЮЛ.

ИНН из площадок отдаёт только «Работа России»; для остальных компанию ищем в ЕГРЮЛ
(egrul.nalog.ru) по названию и принимаем, только если действующее юрлицо с таким
названием ровно одно. Сервис ФНС после ~10 запросов подряд требует капчу, поэтому
запросов за проход немного, между ними пауза, на капчу — перерыв на час, а результаты
кэшируются в таблице company_checks.
"""

import asyncio
import logging
import re
import time
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from src.config import settings
from src.sources import HABR, HH
from src.storage.models import CompanyCheck

logger = logging.getLogger(__name__)

EGRUL_URL = "https://egrul.nalog.ru/"
FOUND = "found"
AMBIGUOUS = "ambiguous"
NOT_FOUND = "not_found"
PRIVATE = "private"

FRESH_FOUND = timedelta(days=30)
FRESH_OTHER = timedelta(days=7)
LOOKUPS_PER_PASS = 6
LOOKUP_INTERVAL_SECONDS = 8.0
CAPTCHA_PAUSE_SECONDS = 3600

# «ИП Иванов…», «Частное лицо», самозанятые и ФИО вместо названия компании.
_PRIVATE_RE = re.compile(
    r"^(?:ип|индивидуальный предприниматель)(?![a-zа-яё])"
    r"|частн\w* (?:лицо|работодатель|рекрутер)"
    r"|самозанят"
)
_PATRONYMIC_RE = re.compile(r"(?:вич|вна|ична|кызы|оглы|улы)$")
_LEGAL_FORMS = (
    "общество с ограниченной ответственностью",
    "непубличное акционерное общество",
    "публичное акционерное общество",
    "акционерное общество",
    "автономная некоммерческая организация",
    "ассоциация",
    "группа компаний",
    "ооо",
    "оао",
    "зао",
    "пао",
    "нао",
    "ао",
    "ано",
    "нко",
    "фгуп",
    "гуп",
    "муп",
    "фгбу",
    "гбу",
    "гк",
    "llc",
    "ltd",
    "inc",
)
_LEGAL_FORM_RE = re.compile(
    r"(?<![a-zа-яё0-9])(?:"
    + "|".join(re.escape(form) for form in _LEGAL_FORMS)
    + r")(?![a-zа-яё0-9])"
)


def is_private(employer: str | None, inn: str | None = None) -> bool:
    """Частное лицо или ИП: по названию или по ИНН (у физлиц он из 12 цифр)."""
    if inn and len(inn) == 12:
        return True
    if not employer:
        return False
    text = " ".join(employer.casefold().replace("ё", "е").split())
    if _PRIVATE_RE.search(text):
        return True
    words = re.findall(r"[а-я]+", text)
    has_form = _LEGAL_FORM_RE.search(text) is not None
    return len(words) == 3 and not has_form and _PATRONYMIC_RE.search(words[-1]) is not None


def normalize_company(name: str) -> str:
    """Название без формы собственности, кавычек и приписок: «ООО "Рога", IT» → «рога»."""
    text = name.casefold().replace("ё", "е")
    # Приписки hh.ru: «Красное & Белое, розничная сеть», «Северсталь. IT & Digital».
    text = re.split(r",|\.\s", text, maxsplit=1)[0]
    text = _LEGAL_FORM_RE.sub(" ", text)
    text = re.sub(r"[^\w&+]+", " ", text)
    return " ".join(text.split())


def company_key(employer: str | None, inn: str | None) -> str | None:
    if inn:
        return f"inn:{inn}"
    normalized = normalize_company(employer) if employer else ""
    return f"name:{normalized}" if normalized else None


def reviews_url(source: str, employer: str | None, signals: dict) -> str | None:
    """Где почитать отзывы сотрудников о компании."""
    if source == HH and signals.get("employer_id"):
        return f"https://hh.ru/employer/{signals['employer_id']}"
    if source == HABR and signals.get("company_href"):
        return f"https://career.habr.com{signals['company_href']}"
    if employer:
        return f"https://hh.ru/employers_list?query={quote(employer)}&areaId=113"
    return None


def history_url(employer: str | None, company: dict | None) -> str | None:
    """Карточка компании с историей (регистрация, изменения, суды, финансы)."""
    if company and company.get("inn"):
        return f"https://checko.ru/search?query={company['inn']}"
    if employer:
        return f"https://checko.ru/search?query={quote(employer)}"
    return None


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%d.%m.%Y").date()
    except ValueError:
        return None


def pick_company(rows: list[dict], *, inn: str | None = None, name: str | None = None) -> dict:
    """Что найдено в ЕГРЮЛ: запись или почему её нет. rows — выдача egrul.nalog.ru."""
    if inn:
        matches = [row for row in rows if row.get("i") == inn]
    else:
        wanted = normalize_company(name or "")
        # По названию — только действующие: однофамилец-банкрот не про эту вакансию.
        matches = [
            row
            for row in rows
            if not row.get("e") and normalize_company(row.get("c") or row.get("n") or "") == wanted
        ]
    if not matches:
        return {"status": NOT_FOUND}
    if all(row.get("k") == "fl" for row in matches):
        return {"status": PRIVATE, "candidates": len(matches)}
    if len(matches) > 1:
        return {"status": AMBIGUOUS, "candidates": len(matches)}
    row = matches[0]
    return {
        "status": FOUND,
        "inn": row.get("i"),
        "ogrn": row.get("o"),
        "name": (row.get("c") or row.get("n") or "").strip(),
        "registered": _parse_date(row.get("r")),
        "closed": _parse_date(row.get("e")),
        "candidates": 1,
    }


class EgrulBlocked(Exception):
    """ФНС просит капчу — до конца паузы не спрашиваем."""


class EgrulClient:
    _blocked_until = 0.0  # общий для всех клиентов процесса

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        options: dict = {
            "headers": {"User-Agent": settings.browser_user_agent, "Accept": "application/json"},
            "timeout": 20,
            "follow_redirects": True,
        }
        if transport is not None:
            options["transport"] = transport
        else:
            options["proxy"] = settings.hh_proxy_url or None
        self._client = httpx.AsyncClient(**options)

    @classmethod
    def blocked(cls) -> bool:
        return time.monotonic() < cls._blocked_until

    async def search(self, query: str) -> list[dict]:
        if self.blocked():
            raise EgrulBlocked
        response = await self._client.post(EGRUL_URL, data={"query": query})
        response.raise_for_status()
        token = response.json()
        if token.get("captchaRequired") or not token.get("t"):
            EgrulClient._blocked_until = time.monotonic() + CAPTCHA_PAUSE_SECONDS
            logger.warning("ЕГРЮЛ просит капчу — проверки компаний на паузе на час")
            raise EgrulBlocked
        for _ in range(5):
            result = await self._client.get(f"{EGRUL_URL}search-result/{token['t']}")
            result.raise_for_status()
            data = result.json()
            if data.get("status") != "wait":
                return data.get("rows") or []
            await asyncio.sleep(1)
        return []

    async def close(self) -> None:
        await self._client.aclose()


def snapshot(check: CompanyCheck | None) -> dict | None:
    """Запись кэша в виде, который понимают reliability и сообщения."""
    if check is None:
        return None
    return {
        "status": check.status,
        "inn": check.inn,
        "ogrn": check.ogrn,
        "name": check.name,
        "registered": check.registered,
        "closed": check.closed,
        "candidates": check.candidates,
        # inn — ИНН дала площадка; name — единственное совпадение по названию, а это
        # может быть и однофамилец бренда.
        "by": "inn" if check.key.startswith("inn:") else "name",
    }


async def load_checks(session, keys: set[str]) -> dict[str, dict]:
    if not keys:
        return {}
    checks = await session.scalars(select(CompanyCheck).where(CompanyCheck.key.in_(keys)))
    return {check.key: snapshot(check) for check in checks}


class CompanyChecker:
    """Проверки компаний на один проход: кэш в БД, несколько запросов в ЕГРЮЛ с паузами."""

    def __init__(self, budget: int = LOOKUPS_PER_PASS, egrul: EgrulClient | None = None) -> None:
        self.budget = budget
        self._egrul = egrul
        self._last_lookup = 0.0

    async def __aenter__(self) -> "CompanyChecker":
        return self

    async def __aexit__(self, *exc_info) -> None:
        if self._egrul is not None:
            await self._egrul.close()

    async def check(
        self,
        session,
        key: str | None,
        *,
        employer: str | None,
        inn: str | None = None,
        lookup: bool = True,
    ) -> dict | None:
        """Сведения о компании из кэша или ЕГРЮЛ; None — проверить сейчас нельзя.

        lookup=False — только кэш, без запроса в ЕГРЮЛ.
        """
        if key is None:
            return None
        cached = await session.scalar(select(CompanyCheck).where(CompanyCheck.key == key))
        if cached is not None:
            fresh = FRESH_FOUND if cached.status == FOUND else FRESH_OTHER
            if cached.checked_at >= datetime.now(UTC) - fresh:
                return snapshot(cached)
        if not lookup or self.budget <= 0 or EgrulClient.blocked():
            return snapshot(cached)

        self.budget -= 1
        if self._egrul is None:
            self._egrul = EgrulClient()
        wait = self._last_lookup + LOOKUP_INTERVAL_SECONDS - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            query = inn or normalize_company(employer or "")
            rows = await self._egrul.search(query)
        except EgrulBlocked:
            self.budget = 0
            return snapshot(cached)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("ЕГРЮЛ: %s не проверена: %r", key, exc)
            return snapshot(cached)
        except Exception:
            # Неожиданный ответ ФНС не должен ронять проход парсера.
            logger.exception("ЕГРЮЛ: %s — непонятный ответ", key)
            return snapshot(cached)
        finally:
            self._last_lookup = time.monotonic()

        found = pick_company(rows, inn=inn, name=employer)
        values = {
            "status": found["status"],
            "inn": found.get("inn"),
            "ogrn": found.get("ogrn"),
            "name": found.get("name"),
            "registered": found.get("registered"),
            "closed": found.get("closed"),
            "candidates": found.get("candidates", 0),
            "checked_at": datetime.now(UTC),
        }
        # Upsert, а не add: ту же компанию в это же время может записать другой проход
        # (итоги дня, «Проверить сейчас») — уникальный key не должен ронять ни один из них.
        statement = insert(CompanyCheck).values(key=key, **values)
        await session.execute(
            statement.on_conflict_do_update(index_elements=[CompanyCheck.key], set_=values)
        )
        return snapshot(CompanyCheck(key=key, **values))
