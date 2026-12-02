"""Проверка вакансии на надёжность: балл 0–100, вердикт и причины.

Смотрим только то, что площадки отдают в выдаче (страницу каждой вакансии не грузим:
это сотни лишних запросов через прокси). Сигналы собирают клиенты площадок в
item["signals"], в БД они лежат в vacancy_details. Балл считается при каждом отчёте,
поэтому правила можно менять без пересчёта базы.
"""

import re
from dataclasses import dataclass, field

from src.sources import GETMATCH, HABR, HH, TRUDVSEM

BASE_SCORE = 50
RELIABLE_FROM = 70
CHECK_FROM = 45

RELIABLE = "reliable"
CHECK = "check"
SUSPICIOUS = "suspicious"

LEVEL_LABELS = {
    RELIABLE: "✅ надёжная",
    CHECK: "⚠️ проверить",
    SUSPICIOUS: "❌ подозрительная",
}

# Отзывов меньше — рейтинг не показателен.
MIN_REVIEWS = 5
# «Без опыта» и столько на руки — типичная приманка.
NO_EXPERIENCE_SALARY_CAP = 200_000
SALARY_SANITY_CAP = 1_500_000

# Слова из названий вакансий-ловушек: «заработок», МЛМ, «работа на дому», вложения.
SCAM_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"заработ", "заработок"),
    (r"(?:пассивн\w*|высок\w*|стабильн\w*) доход", "обещание дохода"),
    (r"без вложений", "«без вложений»"),
    (r"ежедневн\w* (?:выплат|оплат)", "ежедневные выплаты"),
    (r"подработ", "подработка"),
    (r"на дому", "«работа на дому»"),
    (r"сетев\w* маркетинг|mlm|млм", "сетевой маркетинг"),
    (r"инвестиц", "инвестиции"),
    (r"оператор\w* пк|набор\w* текст", "«оператор ПК / набор текста»"),
    (r"платн\w* обучен|обучение за (?:ваш|свой) сч[её]т", "платное обучение"),
)


@dataclass
class Reliability:
    score: int
    level: str
    reasons: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return LEVEL_LABELS[self.level]

    def summary(self, limit: int | None = None) -> str:
        reasons = self.reasons if limit is None else self.reasons[:limit]
        return "; ".join(reasons)


def _level(score: int) -> str:
    if score >= RELIABLE_FROM:
        return RELIABLE
    if score >= CHECK_FROM:
        return CHECK
    return SUSPICIOUS


def _rating_points(rating: float | None, reviews: int | None) -> tuple[int, str | None]:
    if rating is None:
        return 0, None
    if reviews is not None and reviews < MIN_REVIEWS:
        return 0, None
    about = f"рейтинг {rating:.1f}" + (f" ({reviews} отз.)" if reviews else "")
    if rating >= 4.0:
        return 10, f"хороший {about}"
    if rating < 3.0:
        return -15, f"низкий {about}"
    return 0, about


def assess(
    *,
    name: str,
    employer: str | None,
    source: str,
    salary_from: int | None = None,
    salary_to: int | None = None,
    has_salary: bool | None = None,
    signals: dict | None = None,
    experience: str | None = None,
) -> Reliability:
    """Оценка вакансии. signals=None — о вакансии нет данных площадки (найдена до проверок)."""
    points = BASE_SCORE
    plus: list[str] = []
    minus: list[str] = []

    def add(delta: int, reason: str) -> None:
        nonlocal points
        points += delta
        (plus if delta > 0 else minus).append(reason)

    known = signals is not None
    signals = signals or {}

    if not employer:
        if signals.get("incognito"):
            add(-10, "компания скрыта площадкой")
        else:
            add(-25, "компания не указана")

    if source == HH and known:
        if signals.get("verified"):
            add(15, "проверенный работодатель hh.ru")
        elif not signals.get("employer_id"):
            add(-15, "нет страницы работодателя на hh.ru")
        if signals.get("hr_brand"):
            add(5, "премия «HR-бренд»")
        if signals.get("hh_rating"):
            add(5, "в рейтинге работодателей hh.ru")
    elif source == HABR and known:
        if signals.get("accredited"):
            add(15, "аккредитованная IT-компания")
    elif source == GETMATCH:
        add(10, "площадка проверяет вакансии (getmatch)")
    elif source == TRUDVSEM and known:
        if signals.get("registered"):
            add(20, "работодатель сверен с госреестром (ИНН/ОГРН)")
        if signals.get("hr_agency"):
            add(-5, "кадровое агентство")

    delta, reason = _rating_points(signals.get("rating"), signals.get("reviews"))
    if reason is not None:
        if delta:
            add(delta, reason)
        else:
            plus.append(reason)

    top_salary = max(salary_from or 0, salary_to or 0)
    if has_salary is None:
        has_salary = bool(top_salary)
    if known:
        if has_salary:
            add(10, "зарплата указана")
        else:
            add(-5, "зарплата не указана")
    if experience == "noExperience" and top_salary >= NO_EXPERIENCE_SALARY_CAP:
        add(-25, "зарплата не по рынку для «без опыта»")
    elif top_salary >= SALARY_SANITY_CAP:
        add(-15, "подозрительно высокая зарплата")

    title = name.casefold()
    flags = [
        label for pattern, label in SCAM_PATTERNS if re.search(rf"(?<!\w)(?:{pattern})", title)
    ]
    if flags:
        points -= min(20 * len(flags), 40)
        minus.append("в названии: " + ", ".join(flags))

    if not known:
        minus.append("нет данных площадки (вакансия найдена до проверок)")

    score = max(0, min(100, points))
    return Reliability(score=score, level=_level(score), reasons=minus + plus)


def assess_details(
    *,
    name: str,
    employer: str | None,
    source: str,
    details,
    experience: str | None,
) -> Reliability:
    """assess() по записи VacancyDetails из БД (или её отсутствию)."""
    if details is None:
        return assess(name=name, employer=employer, source=source, experience=experience)
    return assess(
        name=name,
        employer=employer,
        source=source,
        salary_from=details.salary_from,
        salary_to=details.salary_to,
        has_salary=bool(details.salary),
        signals=details.signals or {},
        experience=experience,
    )
