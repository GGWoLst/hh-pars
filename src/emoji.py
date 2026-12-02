"""Анимированные (кастомные) эмодзи Telegram в сообщениях бота.

С Bot API 9.4 бот может ставить кастомные эмодзи в свои сообщения в личных чатах и
группах, если у его владельца Telegram Premium; то же — иконки на кнопках
(icon_custom_emoji_id). По умолчанию — DEFAULT_IDS; владелец может заменить любой
смайл командой /emoji (таблица custom_emoji), бот подставляет `<tg-emoji>` вместо
обычного. Пока set_ids не вызван (тесты), везде обычные смайлы.
"""

import re

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity

# Смайлы из шаблонов сообщений → где стоят. Ключи — без вариационного селектора U+FE0F.
SLOTS: dict[str, str] = {
    "🔎": "пресет в новой вакансии",
    "💰": "зарплата",
    "🛡": "надёжность",
    "⭐": "оценка сотрудников",
    "🏛": "ЕГРЮЛ",
    "📝": "ссылки на отзывы и историю",
    "🥇": "топ-1 дня",
    "🥈": "топ-2 дня",
    "🥉": "топ-3 дня",
    "✅": "надёжная / кнопка «Подтвердить»",
    "⚠": "проверить",
    "❌": "подозрительная / кнопка «Отклонить»",
    "🌙": "итоги дня",
}
# Под этим ключом в той же таблице — эффект сообщения (полноэкранная анимация) для итогов.
EFFECT_KEY = "effect:digest"

# Работают сразу, без /emoji: кастомные эмодзи из набора Telegram «Topics» (иконки тем
# форума — любой бот получает их через getForumTopicIconStickers) и эффект «🎉» для итогов.
# Для 🛡, ❌ и медалей в наборе ничего нет — они обычные, пока владелец не выберет в /emoji.
DEFAULT_IDS: dict[str, str] = {
    "🔎": "5309965701241379366",
    "💰": "5350452584119279096",
    "⭐": "5235579393115438657",
    "🏛": "5350548830041415279",
    "📝": "5373251851074415873",
    "✅": "5237699328843200968",
    "⚠": "5379748062124056162",  # ❗ из набора
    "🌙": "5408906741125490282",  # 🏁 из набора
    EFFECT_KEY: "5046509860389126442",  # 🎉 конфетти
}

_ids: dict[str, str] = {}
_TAG_RE = re.compile(r'<tg-emoji emoji-id="\d+">(.*?)</tg-emoji>', re.S)


def base(emoji: str) -> str:
    return emoji.replace("️", "")


def set_ids(mapping: dict[str, str]) -> None:
    _ids.clear()
    _ids.update({base(key) if key != EFFECT_KEY else key: value for key, value in mapping.items()})


def current() -> dict[str, str]:
    return dict(_ids)


def emoji_id(emoji: str) -> str | None:
    return _ids.get(base(emoji))


def effect_id() -> str | None:
    return _ids.get(EFFECT_KEY)


def em(emoji: str) -> str:
    """HTML смайла: анимированный, если владелец его настроил, иначе обычный."""
    custom = emoji_id(emoji)
    return f'<tg-emoji emoji-id="{custom}">{emoji}</tg-emoji>' if custom else emoji


def strip_custom(html: str) -> str:
    """Тот же текст без кастомных эмодзи — если Telegram их не принял."""
    return _TAG_RE.sub(r"\1", html)


def icon_button(emoji: str, text: str, **fields) -> InlineKeyboardButton:
    """Кнопка с анимированной иконкой, если она настроена, иначе смайл в тексте."""
    custom = emoji_id(emoji)
    if custom:
        return InlineKeyboardButton(text=text, icon_custom_emoji_id=custom, **fields)
    return InlineKeyboardButton(text=f"{emoji} {text}", **fields)


def has_icons(markup: InlineKeyboardMarkup | None) -> bool:
    if markup is None:
        return False
    return any(
        (button.model_extra or {}).get("icon_custom_emoji_id")
        for row in markup.inline_keyboard
        for button in row
    )


def plain_markup(markup: InlineKeyboardMarkup | None) -> InlineKeyboardMarkup | None:
    """Клавиатура без иконок-эмодзи (смайл возвращается в текст кнопки)."""
    if markup is None:
        return None
    by_id = {value: key for key, value in _ids.items() if key != EFFECT_KEY}
    rows = []
    for row in markup.inline_keyboard:
        buttons = []
        for button in row:
            fields = button.model_dump(exclude_none=True)
            icon = fields.pop("icon_custom_emoji_id", None)
            if icon:
                fields["text"] = f"{by_id.get(icon, '')} {fields['text']}".strip()
            buttons.append(InlineKeyboardButton(**fields))
        rows.append(buttons)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _utf16_to_index(text: str, offset: int) -> int:
    """Смещение entity (в UTF-16) → индекс в строке Python."""
    units = 0
    for index, char in enumerate(text):
        if units >= offset:
            return index
        units += 2 if ord(char) > 0xFFFF else 1
    return len(text)


def parse_setup(text: str, entities: list[MessageEntity] | None) -> dict[str, str]:
    """Какие смайлы из шаблонов на какие анимированные заменить — по сообщению владельца.

    Два способа, можно вперемешку:
      - просто анимированные версии смайлов («огонёк-💰», «щит-🛡»…) — по смайлу, к
        которому эмодзи привязан в наборе;
      - «💰 <анимированный>» — обычный смайл, а за ним любой анимированный: так можно
        поставить эмодзи с другим базовым смайлом.
    """
    found: dict[str, str] = {}
    previous_end = 0
    for entity in sorted(entities or [], key=lambda e: e.offset):
        if entity.type != "custom_emoji" or not entity.custom_emoji_id:
            continue
        start = _utf16_to_index(text, entity.offset)
        end = _utf16_to_index(text, entity.offset + entity.length)
        # Обычный текст перед эмодзи — от предыдущего эмодзи или начала строки.
        line_start = text.rfind("\n", 0, start) + 1
        before = base(text[max(previous_end, line_start) : start])
        previous_end = end

        slot = None
        for char in reversed(before):
            if char in SLOTS:
                slot = char
                break
        if slot is None:
            alt = base(entity.extract_from(text))
            slot = alt if alt in SLOTS else None
        if slot is not None:
            found[slot] = entity.custom_emoji_id
    return found
