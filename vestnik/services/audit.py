"""Журнал действий людей и бота."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from vestnik.db.models import ActionLog


def record(s: Session, actor_id: int, action: str, target: str = "", **data) -> ActionLog:
    row = ActionLog(actor_id=actor_id, action=action, target=str(target), data=data)
    s.add(row)
    s.flush()
    return row


def recent(s: Session, limit: int = 15, offset: int = 0) -> list[ActionLog]:
    return list(s.scalars(select(ActionLog).order_by(ActionLog.id.desc()).limit(limit).offset(offset)))
