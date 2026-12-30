"""Очередь публикаций. Правило: сомневаемся, ушёл ли пост, — не повторяем, а спрашиваем человека."""

from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from vestnik.config import TZ
from vestnik.db.models import Post, PostStatus, Publication, PubState, now
from vestnik.services import settings


def enqueue(s: Session, post: Post) -> bool:
    """False — пост уже стоял в очереди или вышел."""
    old = s.scalar(select(Publication).where(Publication.post_id == post.id))
    if old and old.state not in (PubState.CANCELLED, PubState.FAILED):
        return False
    if old:
        old.state, old.error, old.attempts, old.not_before = PubState.QUEUED, "", 0, now()
    else:
        s.add(Publication(post_id=post.id, state=PubState.QUEUED, position=_last_position(s) + 1))
    post.status = PostStatus.QUEUED
    s.flush()
    return True


def _last_position(s: Session) -> int:
    return s.scalar(select(func.max(Publication.position))) or 0


def is_night(moment: datetime, night_from: int, night_to: int) -> bool:
    hour = moment.astimezone(TZ).hour
    if night_from == night_to:
        return False
    if night_from < night_to:
        return night_from <= hour < night_to
    return hour >= night_from or hour < night_to


def pending(s: Session, limit: int = 20) -> list[Publication]:
    return list(
        s.scalars(
            select(Publication)
            .join(Post)
            .where(Publication.state == PubState.QUEUED)
            .order_by(Post.urgent.desc(), Publication.position, Publication.id)
            .limit(limit)
        )
    )


def next_to_send(s: Session, moment: datetime | None = None) -> Publication | None:
    """Что можно отправить прямо сейчас с учётом стоп-крана, режима, ночи и интервала."""
    moment = moment or now()
    if settings.get(s, "stopped") or settings.get(s, "mode") == "dry_run":
        return None
    night = is_night(moment, settings.get(s, "night_from"), settings.get(s, "night_to"))
    last = s.scalar(
        select(func.max(Publication.sent_at))
        .join(Post)
        .where(Publication.state == PubState.SENT, Post.urgent.is_(False))
    )
    gap = timedelta(minutes=settings.get(s, "post_interval_min"))
    calm = not night and (last is None or moment - last >= gap)
    for pub in pending(s, 100):
        if pub.not_before <= moment and (pub.post.urgent or calm):
            return pub
    return None


def claim(s: Session, pub_id: int) -> bool:
    """Атомарно забирает запись: второй отправитель или повторное нажатие получит False."""
    done = s.execute(
        update(Publication)
        .where(Publication.id == pub_id, Publication.state == PubState.QUEUED)
        .values(state=PubState.SENDING, attempts=Publication.attempts + 1)
    )
    return done.rowcount == 1


def recover(s: Session) -> list[int]:
    """После падения: записи, застрявшие в отправке, могли уже выйти. Повторять нельзя."""
    stuck = list(s.scalars(select(Publication).where(Publication.state == PubState.SENDING)))
    for pub in stuck:
        pub.state = PubState.UNCERTAIN
        pub.error = "бот остановился во время отправки: проверьте тему"
    return [p.id for p in stuck]


def resolve_uncertain(s: Session, pub_id: int, was_sent: bool) -> bool:
    pub = s.get(Publication, pub_id)
    if pub is None or pub.state != PubState.UNCERTAIN:
        return False
    if was_sent:
        pub.state, pub.sent_at = PubState.SENT, now()
        pub.post.status = PostStatus.PUBLISHED
    else:
        pub.state, pub.error, pub.not_before = PubState.QUEUED, "", now()
    return True


def cancel(s: Session, pub_id: int) -> bool:
    done = s.execute(
        update(Publication)
        .where(Publication.id == pub_id, Publication.state == PubState.QUEUED)
        .values(state=PubState.CANCELLED)
    )
    if done.rowcount:
        pub = s.get(Publication, pub_id, populate_existing=True)
        pub.post.status = PostStatus.REVIEW
        pub.post.stage = "снято с очереди"
    return done.rowcount == 1


def move_first(s: Session, pub_id: int) -> bool:
    pub = s.get(Publication, pub_id)
    if pub is None or pub.state != PubState.QUEUED:
        return False
    first = s.scalar(select(func.min(Publication.position)).where(Publication.state == PubState.QUEUED))
    pub.position = (first or 0) - 1
    return True
