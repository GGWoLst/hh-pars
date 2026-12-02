from datetime import UTC, datetime, timedelta
from io import BytesIO

from openpyxl import load_workbook

from src.digest import format_header, format_top_item, pick_top, unique_rows
from src.excel_report import MSK, build_workbook, make_row
from src.storage.models import FoundVacancy, SearchPreset, VacancyDetails

PRESET = SearchPreset(user_id=1, profession="backend", stack="python", experience=None, area="1")
NOW = datetime(2026, 12, 2, 19, 0, tzinfo=UTC)


def row(
    n: int,
    *,
    employer: str | None = "Acme",
    salary_to: int | None = None,
    signals: dict | None = None,
    decision: str | None = None,
    vacancy_id: str | None = None,
    minutes_ago: int = 0,
):
    vacancy = FoundVacancy(
        id=n,
        preset_id=1,
        vacancy_id=vacancy_id or str(n),
        name=f"Python <dev> {n}",
        employer=employer,
        url=f"https://hh.ru/vacancy/{n}",
        found_at=NOW - timedelta(minutes=minutes_ago),
    )
    details = None
    if signals is not None:
        details = VacancyDetails(
            salary=f"до {salary_to} ₽" if salary_to else None,
            salary_from=None,
            salary_to=salary_to,
            signals=signals,
        )
    return make_row(vacancy, PRESET, decision, details)


VERIFIED = {"verified": True, "employer_id": "1"}


def test_top_prefers_reliable_then_salary_and_skips_decided_and_suspicious() -> None:
    rows = [
        row(1, signals=VERIFIED),  # 60: без зарплаты
        row(2, signals=VERIFIED, salary_to=300000),  # 75 + бонус 15 за зарплату
        row(3, signals=VERIFIED, salary_to=300000, decision="rejected"),
        row(4, employer=None, signals={}),  # 5: подозрительная
        row(5, signals={"employer_id": "1"}, salary_to=100000),  # 60 + 5
        row(6, signals=VERIFIED, salary_to=120000),  # 75 + 6
    ]
    assert [r.vacancy.id for r in pick_top(rows)] == [2, 6, 5]


def test_unique_rows_keeps_one_row_per_vacancy() -> None:
    rows = [row(1, vacancy_id="habr:9"), row(2, vacancy_id="habr:9"), row(3)]
    assert [r.vacancy.id for r in unique_rows(rows)] == [1, 3]


def test_header_counts_sources_and_levels() -> None:
    rows = [row(1, signals=VERIFIED), row(2, employer=None, signals={}, vacancy_id="habr:2")]
    top = pick_top(rows)
    text = format_header(rows, top, NOW.astimezone(MSK))
    assert "Итоги дня · 02.12" in text
    assert "За сутки найдено: 2 (hh.ru 1, Хабр Карьера 1)" in text
    assert "✅ надёжная: 0 · ⚠️ проверить: 1 · ❌ подозрительная: 1" in text
    assert "Топ-1" in text


def test_header_without_vacancies() -> None:
    assert "не нашлось" in format_header([], [], NOW.astimezone(MSK))


def test_top_item_escapes_html() -> None:
    lines = format_top_item(0, row(1, signals=VERIFIED, salary_to=150000)).split("\n")
    assert lines[:6] == [
        "🥇 <b>Backend-разработчик · Python · Любой опыт · Москва</b>",
        "Python &lt;dev&gt; 1",
        "Acme",
        "💰 до 150000 ₽",
        "🛡 75/100 ✅ надёжная · ⭐ оценок нет",
        "<i>проверенный работодатель hh.ru; зарплата указана</i>",
    ]
    assert lines[6].startswith('📝 <a href="https://hh.ru/employer/1">отзывы сотрудников</a>')
    assert lines[-1] == "hh.ru: https://hh.ru/vacancy/1"


def test_private_employers_are_dropped_from_rows() -> None:
    assert row(1, employer="ИП Иванов Иван Иванович", signals={}).is_private
    assert not row(2, signals=VERIFIED).is_private


def test_workbook_has_reliability_columns() -> None:
    rows = [row(1, signals=VERIFIED, salary_to=150000), row(2, employer=None, signals={})]
    sheet = load_workbook(BytesIO(build_workbook(rows)))["Вакансии"]
    header = [cell.value for cell in sheet[1]]
    assert header[:4] == ["Найдено (МСК)", "Надёжность", "Вердикт", "Почему"]
    first = [cell.value for cell in sheet[2]]
    assert first[0] == "2026-12-02 22:00"  # 19:00 UTC — это 22:00 МСК
    assert first[1:3] == [75, "✅ надёжная"]
    assert header[6:8] == ["Оценка сотрудников", "ЕГРЮЛ"]
    assert first[7] == "не проверялась"
    assert sheet.cell(2, 13).hyperlink.target == "https://hh.ru/employer/1"
    assert sheet.cell(2, 15).hyperlink.target == "https://hh.ru/vacancy/1"
    assert sheet.cell(3, 3).value == "❌ подозрительная"
