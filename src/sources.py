"""Площадки, с которых бот берёт вакансии."""

HH = "hh"
HABR = "habr"
TRUDVSEM = "trudvsem"
GETMATCH = "getmatch"

SOURCE_LABELS = {
    HH: "hh.ru",
    HABR: "Хабр Карьера",
    TRUDVSEM: "Работа России",
    GETMATCH: "getmatch",
}

# Откликаться от имени владельца бот умеет только здесь; на остальных — вручную на сайте.
APPLY_SOURCES = (HH, HABR)

# id вакансий в found_vacancies общие для всех площадок: у hh.ru это голое число,
# у остальных — с префиксом «<площадка>:». Так колонка остаётся уникальной без миграции.
HABR_ID_PREFIX = f"{HABR}:"
TRUDVSEM_ID_PREFIX = f"{TRUDVSEM}:"
GETMATCH_ID_PREFIX = f"{GETMATCH}:"


def source_of(vacancy_id: str) -> str:
    prefix, sep, _ = vacancy_id.partition(":")
    return prefix if sep and prefix in SOURCE_LABELS else HH
