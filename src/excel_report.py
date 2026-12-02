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
from src.company import PRIVATE, history_url, is_private, load_checks, reviews_url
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
from src.vacancy_card import company_text, rating_text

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
_LINK_FONT = Font(color="0563C1", underline="single")

_COLUMNS = (
    # заголовок, ширина
    ("Найдено (МСК)", 17),
    ("Надёжность", 11),
    ("Вердикт", 18),
    ("Почему", 60),
    ("Вакансия", 45),
    ("Компания", 30),
    ("Оценка сотрудников", 18),
    ("ЕГРЮЛ", 45),
    ("Зарплата", 22),
    ("Площадка", 15),
    ("Пресет", 45),
    ("Решение", 22),
    ("Отзывы сотрудников", 22),
    ("История компании", 22),
    ("Ссылка", 45),
)
# Колонки-ссылки: номер (с 1) → подпись в ячейке.
_LINK_COLUMNS = {13: "отзывы", 14: "история", 15: None}


@dataclass
class ReportRow:
    vacancy: FoundVacancy
    preset: SearchPreset
    decision: str | None
    details: VacancyDetails | None
    reliability: Reliability
    company: dict | None = None

    @property
    def source(self) -> str:
        return source_of(self.vacancy.vacancy_id)

    @property
    def signals(self) -> dict:
        return (self.details.signals or {}) if self.details else {}

    @property
    def company_key(self) -> str | None:
        return self.signals.get("company_key")

    @property
    def salary(self) -> str | None:
        return self.details.salary if self.details else None

    @property
    def top_salary(self) -> int:
        if self.details is None:
            return 0
        return max(self.details.salary_from or 0, self.details.salary_to or 0)

    @property
    def is_private(self) -> bool:
        if self.company and self.company.get("status") == PRIVATE:
            return True
        return is_private(self.vacancy.employer, self.signals.get("inn"))


async def load_rows(session, user_id: int, since: datetime) -> list[ReportRow]:
    """Вакансии пользователя, найденные начиная с since, свежие первыми, без частников."""
    result = (
        await session.execute(
            select(FoundVacancy, SearchPreset, VacancyDecision.status, VacancyDetails)
            .join(SearchPreset, FoundVacancy.preset_id == SearchPreset.id)
            .outerjoin(VacancyDecision, VacancyDecision.found_vacancy_id == FoundVacancy.id)
            .outerjoin(VacancyDetails, VacancyDetails.found_vacancy_id == FoundVacancy.id)
            .where(SearchPreset.user_id == user_id, FoundVacancy.found_at >= since)
            .order_by(FoundVacancy.found_at.desc())
        )
    ).all()
    keys = {
        details.signals.get("company_key")
        for *_, details in result
        if details is not None and details.signals and details.signals.get("company_key")
    }
    companies = await load_checks(session, keys)
    rows = []
    for vacancy, preset, decision, details in result:
        key = (details.signals or {}).get("company_key") if details else None
        row = make_row(vacancy, preset, decision, details, companies.get(key) if key else None)
        if not row.is_private:
            rows.append(row)
    return rows


def make_row(
    vacancy: FoundVacancy,
    preset: SearchPreset,
    decision: str | None,
    details: VacancyDetails | None,
    company: dict | None = None,
) -> ReportRow:
    reliability = assess_details(
        name=vacancy.name,
        employer=vacancy.employer,
        source=source_of(vacancy.vacancy_id),
        details=details,
        experience=preset.experience,
        company=company,
    )
    return ReportRow(vacancy, preset, decision, details, reliability, company)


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
        signals = row.signals
        company = row.company
        about = company_text(company) or "не проверялась"
        links = {
            13: reviews_url(row.source, vacancy.employer, signals),
            14: history_url(vacancy.employer, company),
            15: vacancy.url,
        }
        sheet.append(
            [
                vacancy.found_at.astimezone(MSK).strftime("%Y-%m-%d %H:%M"),
                row.reliability.score,
                LEVEL_LABELS[row.reliability.level],
                row.reliability.summary(),
                vacancy.name,
                vacancy.employer or "—",
                rating_text(signals).removeprefix("⭐ ") if row.details else "—",
                about.removeprefix("🏛 "),
                row.salary or "—",
                SOURCE_LABELS[row.source],
                preset_label(
                    row.preset.profession, row.preset.stack, row.preset.experience, row.preset.area
                ),
                DECISION_LABELS.get(row.decision, row.decision or ""),
                *[links[column] or "" for column in (13, 14, 15)],
            ]
        )
        current = sheet.max_row
        sheet.cell(current, 3).fill = _LEVEL_FILLS[row.reliability.level]
        sheet.cell(current, 4).alignment = Alignment(wrap_text=True, vertical="top")
        for column, caption in _LINK_COLUMNS.items():
            url = links[column]
            if url:
                cell = sheet.cell(current, column)
                cell.value = caption or url
                cell.hyperlink = url
                cell.font = _LINK_FONT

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
        "Надёжность — балл 0–100 по тому, что площадка показывает в выдаче, и по ЕГРЮЛ. "
        "Старт — 50.",
        f"✅ надёжная — от {RELIABLE_FROM}, ⚠️ проверить — {CHECK_FROM}–{RELIABLE_FROM - 1}, "
        f"❌ подозрительная — ниже {CHECK_FROM}.",
        "Частные лица и ИП в отчёт не попадают: бот пропускает их сразу.",
        "",
        "Плюсы:",
        "  +15 проверенный работодатель hh.ru / аккредитованная IT-компания на Хабре",
        "  +20 «Работа России»: работодатель сверен с госреестром (ИНН/ОГРН)",
        "  +10 getmatch: площадка сама проверяет вакансии",
        "  +10 компания в ЕГРЮЛ 3 года и больше",
        "  +10 оценка сотрудников от 4.0 (если отзывов не меньше 5)",
        "  +5 премия «HR-бренд», +5 участие в рейтинге работодателей hh.ru",
        "  +10 зарплата указана",
        "Минусы:",
        "  −40 компания ликвидирована (по ЕГРЮЛ); −15 зарегистрирована меньше года назад",
        "  −25 компания не указана (−10, если её скрыла getmatch)",
        "  −15 нет страницы работодателя на hh.ru; −15 оценка сотрудников ниже 3.0",
        "  −5 зарплата не указана; −5 кадровое агентство",
        "  −25 зарплата от 200 000 ₽ при «без опыта»; −15 зарплата от 1,5 млн ₽",
        "  −20 за каждое слово-ловушку в названии (заработок, подработка, на дому, "
        "без вложений, МЛМ, инвестиции…), не больше −40",
        "",
        "ЕГРЮЛ: ИНН площадка отдаёт только у «Работы России»; остальные компании бот ищет "
        "в ЕГРЮЛ (egrul.nalog.ru) по точному названию и принимает, только если действующее "
        "юрлицо с таким названием одно. «Не проверялась» — ФНС ограничивает число запросов, "
        "очередь дойдёт позже.",
        "Вакансии, найденные до появления проверки, оцениваются только по названию и компании.",
    ]
    for line in lines:
        sheet.append([line])
