"""Оформление поста: заголовок, суть, пометка источника. Лимиты считаем в единицах UTF-16, как Telegram."""

import re
from dataclasses import dataclass
from html import escape

from vestnik.collectors.base import PLATFORM_NAMES
from vestnik.pipeline.text import PHONE, low, sentences

MESSAGE_LIMIT, CAPTION_LIMIT = 4096, 1024
TITLE_MAX = 90
SENTENCE_MAX = 160  # целая фраза чуть длиннее лучше обрывка
FULL_TEXT = 600  # до этой длины пост идёт целиком
SHORT_TEXT = 700  # длиннее не бывает у краткой версии

FACT = re.compile(
    r"\b\d{1,2}[:.]\d{2}\b|\b\d{1,2}\s+(?:январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр)|\bсегодня\b|\bзавтра\b"
    r"|\bпонедельник|\bвторник|\bсред[ауе]\b|\bчетверг|\bпятниц|\bсуббот|\bвоскресень|\bул(?:ица|ице|\.)|\bадрес|\bтелефон|\bвход\b|\bцена\b|\bстоимост|\bначало\b"
)


@dataclass(slots=True)
class Mark:
    platform: str
    title: str
    url: str


def utf16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def split_title(text: str) -> tuple[str, str]:
    """Заголовок берём только из самого поста: первая строка, фраза или её начало."""
    text = text.strip()
    first_line, _, rest = text.partition("\n")
    first_line, rest = first_line.strip(), rest.strip()
    if len(first_line) <= TITLE_MAX and (rest or len(text) <= TITLE_MAX):
        return _title(first_line), rest
    parts = sentences(text)
    if parts and len(parts[0]) <= TITLE_MAX:
        return _title(parts[0]), text[text.find(parts[0]) + len(parts[0]) :].strip()
    # длинная фраза: режем там, где кончается мысль. «Во вторник, 5 января» резать по запятой нельзя
    head = text[: TITLE_MAX + 1].split("\n")[0]
    cuts = [
        m.start()
        for m in re.finditer(
            r"(?:,(?= (?:где|котор|чтобы|а|но|поэтому|так как|если)\w*)|:|;| [—–](?! \d)) ", head
        )
        if m.start() >= 25
    ]
    if cuts:
        cut = cuts[-1]
        rest = text[cut:].lstrip(" ,:;—–-")
        return _title(text[:cut]), rest[:1].upper() + rest[1:]
    if parts and len(parts[0]) <= SENTENCE_MAX:
        return _title(parts[0]), text[text.find(parts[0]) + len(parts[0]) :].strip()
    cut = head.rfind(" ")
    return _title(text[:cut]) + "…", "…" + text[cut:].strip()


def _title(line: str) -> str:
    line = line.strip().rstrip(".,:;")
    letters = [c for c in line if c.isalpha()]
    if len(letters) > 12 and sum(c.isupper() for c in letters) / len(letters) > 0.8:
        line = line.capitalize()  # КРИК капсом в заголовке не нужен
    return line[:1].upper() + line[1:]


def shorten(body: str, limit: int = SHORT_TEXT, count: int = 4) -> str:
    """До четырёх предложений из текста: первое и самые фактические (когда, где, телефон), в исходном порядке."""
    parts = sentences(body)
    if not parts:
        return ""

    def weight(i: int) -> tuple:
        s = parts[i]
        facts = len(FACT.findall(low(s))) + (2 if PHONE.search(s) else 0)
        return (i != 0, -facts, i)

    chosen: list[int] = []
    size = 0
    for i in sorted(range(len(parts)), key=weight):
        if len(chosen) == count:
            break
        if size + len(parts[i]) + 1 <= limit:
            chosen.append(i)
            size += len(parts[i]) + 1
    if not chosen:
        return cut_words(parts[0], limit)
    return " ".join(parts[i] for i in sorted(chosen))


def cut_words(text: str, limit: int) -> str:
    if utf16(text) <= limit:
        return text
    if limit < 2:
        return ""
    cut = text.encode("utf-16-le")[: (limit - 1) * 2].decode("utf-16-le", "ignore")
    space = cut.rfind(" ")
    return (cut[:space] if space > limit // 2 else cut).rstrip(" ,.;:—–-") + "…"


def compose(text: str, full: bool = False) -> tuple[str, str]:
    """Чистый текст → (заголовок, суть)."""
    title, body = split_title(text)
    if not full and len(body) > FULL_TEXT:
        body = shorten(body)
    return title, body


def mark_line(marks: list[Mark]) -> str:
    """`ВК · Название, MAX · Название` — не больше двух источников."""
    items, seen = [], set()
    for m in marks:
        if (m.platform, m.title) in seen:
            continue
        seen.add((m.platform, m.title))
        name = escape(cut_words(m.title or "источник", 60), quote=False)
        # у закрытого канала MAX публичной ссылки нет, но назвать источник всё равно нужно
        name = f'<a href="{escape(m.url)}">{name}</a>' if m.url else name
        items.append(f"{PLATFORM_NAMES.get(m.platform, '')} · {name}")
    return f"<i>{', '.join(items[:2])}</i>" if items else ""


def visible(html: str) -> int:
    """Лимит Telegram считает текст после разбора разметки."""
    text = re.sub(r"<[^>]+>", "", html)
    for a, b in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&#x27;", "'"), ("&amp;", "&")):
        text = text.replace(a, b)
    return utf16(text)


def render(title: str, body: str, marks: list[Mark], with_media: bool = False) -> str:
    """Готовый HTML. Сокращается только суть: заголовок и пометка помещаются всегда."""
    limit = CAPTION_LIMIT if with_media else MESSAGE_LIMIT
    title = cut_words(title, 200)
    line = mark_line(marks)
    head = f"<b>{escape(title, quote=False)}</b>" if title else ""
    room = limit - visible(head) - visible(line) - 4
    if utf16(body) > room:
        body = shorten(body, min(room, SHORT_TEXT)) if with_media else cut_words(body, room)
        body = cut_words(body, room)
    return "\n\n".join(p for p in (head, escape(body, quote=False), line) if p)
