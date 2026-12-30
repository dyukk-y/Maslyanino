"""Общие инструменты для русского текста: слова, леммы, нормализация, телефоны, эмодзи."""

import hashlib
import re
from functools import lru_cache

import pymorphy3

URL = re.compile(r"(?:https?://|www\.)\S+|\b(?:vk\.com|vk\.cc|t\.me|max\.ru|clck\.ru)/\S+", re.I)
PHONE = re.compile(r"(?<![\d-])(?:\+?7|8)[\s\-(]*\d{3}[\s\-)]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)")
CARD = re.compile(r"(?<!\d)\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4}(?!\d)")
EMOJI = re.compile(
    "[\U0001f000-\U0001faff\U00002600-\U000027bf\U00002b00-\U00002bff\U00002190-\U000021ff\U00002300-\U000023ff\U0000fe0f\U0000200d\U000020e3\U000e0020-\U000e007f]+"
)
WORD = re.compile(r"[а-яa-z]+(?:-[а-яa-z]+)*|\d+", re.I)
HASHTAG = re.compile(r"#[\w@.-]+")
SENTENCE = re.compile(r"(?<=[.!?…])\s+(?=[«\"(—–-]?\s?[А-ЯЁA-Z0-9])|\n+")
# сокращения, после которых точка не заканчивает предложение
ABBR = re.compile(
    r"(?:\b(?:ул|д|кв|г|с|п|пос|рп|р|тел|т|им|пер|пр|стр|обл|руб|тыс|млн|мин|ч|см|др|н|е|к|а|м|кг|га|сот)|\b[А-ЯЁ])\.$"
)

_morph = pymorphy3.MorphAnalyzer()


@lru_cache(maxsize=100_000)
def parse_word(word: str):
    return _morph.parse(word)[0]


@lru_cache(maxsize=20_000)
def parses(word: str) -> list:
    """Метки всех вероятных разборов: «свету» — и свет, и Света."""
    return [p.tag for p in _morph.parse(word)]


def lemma(word: str) -> str:
    return parse_word(word).normal_form.replace("ё", "е")


def low(text: str) -> str:
    return text.lower().replace("ё", "е").replace("\xa0", " ")


def words(text: str) -> list[str]:
    return WORD.findall(low(text))


def lemmas(text: str) -> list[str]:
    return [lemma(w) for w in words(text)]


def normalize(text: str) -> str:
    """Текст без ссылок, эмодзи, хештегов и знаков: для хеша и сравнения дублей."""
    text = HASHTAG.sub(" ", URL.sub(" ", text))
    return " ".join(words(EMOJI.sub(" ", text)))


def text_hash(text: str) -> str:
    norm = normalize(text)
    return hashlib.sha256(norm.encode()).hexdigest() if norm else ""


def sentences(text: str) -> list[str]:
    out: list[str] = []
    for part in SENTENCE.split(text):
        part = part.strip()
        if not part:
            continue
        if out and ABBR.search(out[-1]):
            out[-1] = f"{out[-1]} {part}"
        else:
            out.append(part)
    return out


def person_names(text: str) -> list[str]:
    """Слова с большой буквы, которые словарь считает именем, фамилией или отчеством."""
    found = []
    for w in re.findall(r"\b[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?\b", text):
        tag = parse_word(w.lower()).tag
        if (
            any(g in tag for g in ("Name", "Surn", "Patr"))
            and "Geox" not in tag
            and not low(w).startswith("маслянин")
        ):
            found.append(w)
    return found


def full_names(text: str) -> list[str]:
    """Имя рядом с фамилией или отчеством: «Иван Петров», «Петров И. И.»."""
    out = []
    cap = r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?"
    for m in re.finditer(rf"\b({cap})\s+({cap})\b", text):
        tags = [{g for g in ("Name", "Surn", "Patr") if g in parse_word(w.lower()).tag} for w in m.groups()]
        # фамилии вроде «Полевой» и редкие фамилии словарь за фамилии не считает
        rare = "Name" in tags[0] and "Geox" not in parse_word(m.group(2).lower()).tag
        if tags[0] and (tags[1] or rare):
            out.append(m.group(0))
    out += re.findall(rf"\b{cap}\s+[А-ЯЁ]\.\s?[А-ЯЁ]\.", text)
    out += re.findall(rf"\b[А-ЯЁ]\.\s?[А-ЯЁ]\.\s?{cap}\b", text)
    return out
