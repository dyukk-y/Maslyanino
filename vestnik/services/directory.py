"""Справочник. Телефоны вносит человек с официальной страницы, у каждой записи есть ссылка и дата проверки."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from vestnik.db.models import DirectoryEntry
from vestnik.pipeline.text import lemmas

SECTIONS = {
    "sos": "🚨 Экстренные службы",
    "health": "🏥 Больница и аптеки",
    "gov": "🏛 Администрация и услуги",
    "utilities": "🔌 Коммунальщики",
    "transport": "🚌 Автобусы и дороги",
    "other": "📎 Другое",
}


def entries(s: Session, section: str) -> list[DirectoryEntry]:
    return list(
        s.scalars(
            select(DirectoryEntry)
            .where(DirectoryEntry.section == section)
            .order_by(DirectoryEntry.position, DirectoryEntry.id)
        )
    )


def find(s: Session, query: str, limit: int = 3) -> list[DirectoryEntry]:
    from vestnik.services.search import STOP

    generic = {"телефон", "номер", "адрес", "расписание", "позвонить", "график", "работа", "работать"}
    want = {w for w in lemmas(query) if w not in STOP | generic and len(w) > 2}
    scored = []
    for row in s.scalars(select(DirectoryEntry)):
        have = set(lemmas(f"{row.name} {row.details} {SECTIONS.get(row.section, '')}"))
        if hits := len(want & have):
            scored.append((-hits, row.position, row.id, row))
    return [r for *_, r in sorted(scored, key=lambda x: x[:3])[:limit]]


def parse(text: str) -> dict[str, str]:
    """Название / телефон / подробности / ссылка — каждая строка отдельно, прочерк — пусто."""
    lines = [x.strip() for x in text.strip().split("\n")]
    name, phone, details, url = (["" if x == "-" else x for x in lines] + ["", "", "", ""])[:4]
    if not name:
        raise ValueError("В первой строке нужно название.")
    if not url.startswith(("https://", "http://")):
        raise ValueError("В четвёртой строке нужна ссылка на официальную страницу, откуда взяты данные.")
    return {"name": name[:200], "phone": phone[:200], "details": details[:500], "url": url[:500]}
