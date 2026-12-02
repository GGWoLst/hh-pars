"""Сообщение о вакансии в Telegram (HTML): надёжность, оценка сотрудников, ЕГРЮЛ, ссылки.

Смайлы шаблона идут через em(): у владельца с Telegram Premium они анимированные
(см. src/emoji.py).
"""

from html import escape

from src.company import AMBIGUOUS, FOUND, NOT_FOUND, history_url, reviews_url
from src.emoji import em
from src.reliability import LEVEL_ICONS, LEVEL_TEXT, Reliability, company_age
from src.sources import SOURCE_LABELS


def rating_value(signals: dict) -> str:
    """Средняя оценка компании сотрудниками — как её показывает площадка."""
    rating = signals.get("rating")
    if rating is None:
        return "оценок нет"
    reviews = signals.get("reviews")
    count = f" ({reviews:,} отз.)".replace(",", " ") if reviews else ""
    return f"{rating:.1f}{count}"


def company_text(company: dict | None) -> str | None:
    """Строка о компании по ЕГРЮЛ (без смайла); None — ещё не проверяли."""
    if not company:
        return None
    status = company.get("status")
    if status == FOUND:
        by_name = company.get("by") == "name"
        parts = [f"ИНН {company['inn']}" + (" (найден по названию)" if by_name else "")]
        if company.get("registered"):
            registered = company["registered"]
            parts.append(f"в ЕГРЮЛ с {registered:%Y} г. ({company_age(registered)})")
        if company.get("closed"):
            parts.append(f"ликвидирована {company['closed']:%d.%m.%Y}")
        return " · ".join(parts)
    if status == AMBIGUOUS:
        count = company.get("candidates", 0)
        return f"ЕГРЮЛ: несколько компаний с таким названием ({count}), ИНН не ясен"
    if status == NOT_FOUND:
        return "ЕГРЮЛ: по названию не найдена"
    return None


def links_html(source: str, employer: str | None, signals: dict, company: dict | None) -> str:
    links = []
    reviews = reviews_url(source, employer, signals)
    if reviews:
        links.append(f'<a href="{escape(reviews)}">отзывы сотрудников</a>')
    history = history_url(employer, company)
    if history:
        links.append(f'<a href="{escape(history)}">история компании</a>')
    return " · ".join(links)


def level_html(reliability: Reliability) -> str:
    return f"{em(LEVEL_ICONS[reliability.level])} {LEVEL_TEXT[reliability.level]}"


def render_card(
    *,
    head: str,
    name: str,
    employer: str | None,
    salary: str | None,
    url: str,
    source: str,
    signals: dict,
    company: dict | None,
    reliability: Reliability,
    reasons: bool = False,
) -> str:
    """head — уже готовый HTML (метка пресета или место в топе)."""
    lines = [head, escape(name), escape(employer or "—")]
    if salary:
        lines.append(f"{em('💰')} {escape(salary)}")
    lines.append(
        f"{em('🛡')} {reliability.score}/100 {level_html(reliability)}"
        f" · {em('⭐')} {escape(rating_value(signals))}"
    )
    if reasons and reliability.reasons:
        lines.append(f"<i>{escape(reliability.summary(limit=4))}</i>")
    about = company_text(company)
    if about:
        lines.append(f"{em('🏛')} {escape(about)}")
    links = links_html(source, employer, signals, company)
    if links:
        lines.append(f"{em('📝')} {links}")
    lines.append(f"{SOURCE_LABELS[source]}: {escape(url)}")
    return "\n".join(lines)
