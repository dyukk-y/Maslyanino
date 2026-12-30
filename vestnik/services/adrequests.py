"""Заявки на рекламу. Бот только передаёт их админу и ничего не публикует сам."""

from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from vestnik.db.models import AdRequest, now
from vestnik.services import audit, settings

STATUS = {
    "new": "🆕 новая",
    "work": "🛠 в работе",
    "clarify": "💬 уточняем",
    "rejected": "✖️ отклонена",
    "done": "✅ опубликована",
}
# куда можно перейти из каждого состояния
NEXT = {
    "new": {"work", "clarify", "rejected"},
    "work": {"clarify", "rejected", "done"},
    "clarify": {"work", "rejected", "done"},
    "rejected": set(),
    "done": set(),
}
MAX_OPEN = 5


class TooMany(Exception):
    pass


def create(s: Session, user_id: int, **fields) -> AdRequest:
    open_ = s.scalars(
        select(AdRequest.id).where(
            AdRequest.user_id == user_id, AdRequest.status.in_(("new", "work", "clarify"))
        )
    ).all()
    if len(open_) >= MAX_OPEN:
        raise TooMany
    row = AdRequest(user_id=user_id, **fields)
    s.add(row)
    s.flush()
    return row


def move(s: Session, request_id: int, status: str, admin_id: int, reason: str = "") -> AdRequest | None:
    """Меняет статус, если такой переход возможен. None — заявку уже обработал другой админ."""
    allowed = [a for a, targets in NEXT.items() if status in targets]
    done = s.execute(
        update(AdRequest)
        .where(AdRequest.id == request_id, AdRequest.status.in_(allowed))
        .values(status=status, admin_id=admin_id, reason=reason, updated_at=now())
    )
    if done.rowcount != 1:
        return None
    audit.record(s, admin_id, "ad.status", request_id, status=status)
    return s.get(AdRequest, request_id, populate_existing=True)


def listing(s: Session, status: str = "", limit: int = 15) -> list[AdRequest]:
    q = select(AdRequest).order_by(AdRequest.id.desc()).limit(limit)
    if status == "open":
        q = q.where(AdRequest.status.in_(("new", "work", "clarify")))
    elif status:
        q = q.where(AdRequest.status == status)
    return list(s.scalars(q))


async def remind(app) -> None:
    """Напоминает о заявках, которые никто не трогает."""
    from vestnik.bot.ui import InlineKeyboardMarkup, btn

    with app.db.session() as s:
        edge = now() - timedelta(hours=settings.get(s, "ad_remind_hours"))
        rows = s.scalars(
            select(AdRequest).where(
                AdRequest.status.in_(("new", "work", "clarify")),
                AdRequest.updated_at <= edge,
                (AdRequest.reminded_at.is_(None)) | (AdRequest.reminded_at <= edge),
            )
        ).all()
        ids = [r.id for r in rows]
        # отдельный UPDATE, чтобы напоминание не считалось движением по заявке
        s.execute(
            update(AdRequest)
            .where(AdRequest.id.in_(ids))
            .values(reminded_at=now(), updated_at=AdRequest.updated_at)
        )
    if ids:
        markup = InlineKeyboardMarkup(inline_keyboard=[[btn("Открыть заявки", "ads", arg="open")]])
        await app.tell_staff(
            "ads", "💰 Заявки на рекламу ждут ответа: " + ", ".join(f"№{i}" for i in ids), markup
        )
