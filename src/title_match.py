"""Подходит ли вакансия пресету по названию — для площадок без точных фильтров.

hh.ru ищет по названию сам, у Хабра и getmatch есть фильтры по специализации, а поиск
«Работы России» полнотекстовый и шумный: выдачу досеиваем здесь. Ключи — фрагменты
регулярных выражений; каждый должен начинаться с начала слова.
"""

import re

PROFESSION_KEYWORDS: dict[str, tuple[str, ...]] = {
    "backend": (
        r"back-?end",
        r"бэк-?энд",
        r"бе?кенд",
        r"бэкенд",
        r"программист",
        r"разработчик",
        r"developer",
        r"engineer",
    ),
    "frontend": (
        r"front-?end",
        r"фронт-?энд",
        r"фронтенд",
        r"верстальщик",
        r"react",
        r"vue",
        r"angular",
        r"javascript",
        r"typescript",
    ),
    "fullstack": (r"full-?\s?stack", r"фулл?-?стек"),
    "mobile": (
        r"mobile",
        r"мобильн",
        r"android",
        r"ios(?!\w)",
        r"flutter",
        r"react native",
        r"kotlin",
        r"swift",
    ),
    "data": (
        r"data[\s-]scien",
        r"data engineer",
        r"machine learning",
        r"ml(?!\w)",
        r"машинн\w* обучен",
        r"nlp(?!\w)",
        r"computer vision",
        r"llm",
    ),
    "devops": (r"dev-?ops", r"девопс", r"sre(?!\w)", r"site reliability", r"platform engineer"),
    "qa": (r"qa(?!\w)", r"aqa(?!\w)", r"sdet", r"тестировщик", r"тестирован", r"test"),
    "analyst": (r"аналитик", r"analyst", r"analytics"),
    "sysadmin": (
        r"системн\w* администратор",
        r"сисадмин",
        r"system administrator",
        r"sysadmin",
        r"администратор\w* (?:серв|сет|linux|windows)",
    ),
    "pm": (
        r"project manager",
        r"product manager",
        r"менеджер\w* (?:it-|ит-)?(?:проект|продукт)",
        r"руководител\w* проект",
        r"pm(?!\w)",
        r"проджект",
        r"продакт",
    ),
}

STACK_KEYWORDS: dict[str, tuple[str, ...]] = {
    "python": (r"python", r"django", r"fastapi", r"flask"),
    "java": (r"java(?!\w)", r"spring"),
    "js": (r"javascript", r"typescript", r"js(?!\w)", r"node", r"react", r"vue", r"angular"),
    "go": (r"go(?!\w)", r"golang"),
    "csharp": (r"c#", r"\.net", r"asp\.net", r"dotnet"),
    "php": (r"php", r"laravel", r"symfony", r"битрикс", r"bitrix"),
    "cpp": (r"c\+\+", r"с\+\+", r"cpp(?!\w)"),
    "sql": (r"sql", r"dba(?!\w)", r"postgres", r"oracle", r"clickhouse", r"баз\w* данных"),
    "onec": (r"1[сc](?![a-zа-яё])",),
}


def _matches(text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(rf"(?<!\w){pattern}", text) for pattern in patterns)


def stack_matches(text: str, stack: str) -> bool:
    patterns = STACK_KEYWORDS.get(stack)
    return not patterns or _matches(text.casefold(), patterns)


def title_matches(title: str, profession: str, stack: str) -> bool:
    """Название подходит пресету: есть и профессия, и стек (если он выбран).

    Для бэкенда со стеком хватает стека: «Программист Python» — это он и есть.
    """
    text = title.casefold()
    if not stack_matches(text, stack):
        return False
    if profession == "backend" and stack in STACK_KEYWORDS:
        return True
    patterns = PROFESSION_KEYWORDS.get(profession)
    return not patterns or _matches(text, patterns)
