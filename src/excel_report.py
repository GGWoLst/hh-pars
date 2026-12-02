"""Найденные вакансии пользователя с проверкой надёжности и их выгрузка в Excel.

Общее для кнопки «📊 Отчёт Excel» и для итогов дня (src/digest.py).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import select

from src.bot.keyboards import preset_label
from src.reliability import (
    CHECK,
    CHECK_FROM,
    LEVEL_LABELS,
    RELIABLE,
    RELIABLE_FROM,
    SUSPICIOUS,
    Reliability,
    assess_details,
)
from src.sources import SOURCE_LABELS, source_of
from src.storage.models import FoundVacancy, SearchPreset, VacancyDecision, VacancyDetails

# Москва живёт без перехода на летнее время — фиксированного смещения достаточно,
# а системная база часовых поясов в slim-образе не нужна.
MSK = timezone(timedelta(hours=3), "МСК")

DECISION_LABELS = {
    "applied": "отклик отправлен",
    "rejected": "отклонено",
    "manual": "откликнуться на сайте",
}

_LEVEL_FILLS = {
    RELIABLE: PatternFill("solid", fgColor="C6EFCE"),
    CHECK: PatternFill("solid", fgColor="FFEB9C"),
    SUSPICIOUS: PatternFill("solid", fgColor="FFC7CE"),
}

_COLUMNS = (
    # заголовок, ширина
    ("Найдено (МСК)", 17),
    ("Надёжность", 11),
    ("Вердикт", 18),
    ("Почему", 60),
    ("Вакансия", 45),
    ("Компания", 30),
    ("Зарплата", 22),
    ("Площадка", 15),
    ("Пресет", 45),
    ("Решение", 22),
    ("Ссылка", 45),
)


@dataclass
class ReportRow:
    vacancy: FoundVacancy
    preset: SearchPreset
    decision: str | None
    details: VacancyDetails | None
    reliability: Reliability

    @property
    def source(self) -> str:
        return source_of(self.vacancy.vacancy_id)

    @property
    def salary(self) -> str | None:
        return self.details.salary if self.details else None

    @property
    def top_salary(self) -> int:
        if self.details is None:
            return 0
        return max(self.details.salary_from or 0, self.details.salary_to or 0)


async def load_rows(session, user_id: int, since: datetime) -> list[ReportRow]:
    """Вакансии пользователя, найденные начиная с since, свежие первыми."""
    result = await session.execute(
        select(FoundVacancy, SearchPreset, VacancyDecision.status, VacancyDetails)
        .join(SearchPreset, FoundVacancy.preset_id == SearchPreset.id)
        .outerjoin(VacancyDecision, VacancyDecision.found_vacancy_id == FoundVacancy.id)
        .outerjoin(VacancyDetails, VacancyDetails.found_vacancy_id == FoundVacancy.id)
        .where(SearchPreset.user_id == user_id, FoundVacancy.found_at >= since)
        .order_by(FoundVacancy.found_at.desc())
    )
    return [
        make_row(vacancy, preset, decision, details)
        for vacancy, preset, decision, details in result
    ]


def make_row(
    vacancy: FoundVacancy,
    preset: SearchPreset,
    decision: str | None,
    details: VacancyDetails | None,
) -> ReportRow:
    reliability = assess_details(
        name=vacancy.name,
        employer=vacancy.employer,
        source=source_of(vacancy.vacancy_id),
        details=details,
        experience=preset.experience,
    )
    return ReportRow(vacancy, preset, decision, details, reliability)


def build_workbook(rows: list[ReportRow]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Вакансии"
    sheet.append([title for title, _ in _COLUMNS])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for index, (_, width) in enumerate(_COLUMNS, start=1):
        sheet.column_dimensions[sheet.cell(1, index).column_letter].width = width

    for row in rows:
        vacancy = row.vacancy
        sheet.append(
            [
                vacancy.found_at.astimezone(MSK).strftime("%Y-%m-%d %H:%M"),
                row.reliability.score,
                LEVEL_LABELS[row.reliability.level],
                row.reliability.summary(),
                vacancy.name,
                vacancy.employer or "—",
                row.salary or "—",
                SOURCE_LABELS[row.source],
                preset_label(
                    row.preset.profession, row.preset.stack, row.preset.experience, row.preset.area
                ),
                DECISION_LABELS.get(row.decision, row.decision or ""),
                vacancy.url,
            ]
        )
        current = sheet.max_row
        sheet.cell(current, 3).fill = _LEVEL_FILLS[row.reliability.level]
        sheet.cell(current, 4).alignment = Alignment(wrap_text=True, vertical="top")
        link = sheet.cell(current, len(_COLUMNS))
        link.hyperlink = vacancy.url
        link.font = Font(color="0563C1", underline="single")

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    _add_legend(workbook)

    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _add_legend(workbook: Workbook) -> None:
    sheet = workbook.create_sheet("Как считается")
    sheet.column_dimensions["A"].width = 100
    lines = [
        "Надёжность — балл 0–100 по тому, что площадка показывает в выдаче. Старт — 50.",
        f"✅ надёжная — от {RELIABLE_FROM}, ⚠️ проверить — {CHECK_FROM}–{RELIABLE_FROM - 1}, "
        f"❌ подозрительная — ниже {CHECK_FROM}.",
        "",
        "Плюсы:",
        "  +15 проверенный работодатель hh.ru / аккредитованная IT-компания на Хабре",
        "  +20 «Работа России»: работодатель сверен с госреестром (ИНН/ОГРН)",
        "  +10 getmatch: площадка сама проверяет вакансии",
        "  +10 рейтинг компании от 4.0 (если отзывов не меньше 5)",
        "  +5 премия «HR-бренд», +5 участие в рейтинге работодателей hh.ru",
        "  +10 зарплата указана",
        "Минусы:",
        "  −25 компания не указана (−10, если её скрыла getmatch)",
        "  −15 нет страницы работодателя на hh.ru; −15 рейтинг ниже 3.0",
        "  −5 зарплата не указана; −5 кадровое агентство",
        "  −25 зарплата от 200 000 ₽ при «без опыта»; −15 зарплата от 1,5 млн ₽",
        "  −20 за каждое слово-ловушку в названии (заработок, подработка, на дому, "
        "без вложений, МЛМ, инвестиции…), не больше −40",
        "",
        "Вакансии, найденные до появления проверки, оцениваются только по названию и компании.",
    ]
    for line in lines:
        sheet.append([line])
