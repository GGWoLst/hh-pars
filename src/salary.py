"""Зарплата в рублях: разбор текста с площадок и единый вид для сообщений."""

import re

# «от 150 000 ₽», «100 000 – 180 000 ₽ за месяц», «до 90 000 ₽». Разряды на сайтах
# разделяют обычным, неразрывным или узким пробелом — к пробелу их приводим заранее.
_RUB_RE = re.compile(
    r"(?:(?P<prefix>от|до)\s+)?(?P<lo>\d{1,3}(?: \d{3})+|\d+)"
    r"(?:\s*[–—-]\s*(?P<hi>\d{1,3}(?: \d{3})+|\d+))?\s*₽"
)
_SPACES_RE = re.compile("[\\s   ]+")
# getmatch вставляет в вилку невидимый соединитель U+200D: «— 200 000 ₽/мес».
_INVISIBLE_RE = re.compile("[​-‍⁠]")


def _number(text: str | None) -> int | None:
    return int(text.replace(" ", "")) if text else None


def normalize_spaces(text: str) -> str:
    return _SPACES_RE.sub(" ", _INVISIBLE_RE.sub("", text)).strip()


def parse_rub(text: str) -> tuple[int | None, int | None]:
    """Вилка (от, до) из первой суммы в рублях в тексте; (None, None) — её нет."""
    match = _RUB_RE.search(normalize_spaces(text))
    if match is None:
        return None, None
    lo, hi = _number(match["lo"]), _number(match["hi"])
    if match["prefix"] == "до" and hi is None:
        return None, lo
    return lo, hi


def format_rub(lo: int | None, hi: int | None) -> str | None:
    def fmt(value: int) -> str:
        return f"{value:,}".replace(",", " ")

    if lo and hi and hi != lo:
        return f"{fmt(lo)} – {fmt(hi)} ₽"
    if lo:
        return f"от {fmt(lo)} ₽"
    if hi:
        return f"до {fmt(hi)} ₽"
    return None
