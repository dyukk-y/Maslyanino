"""Решения по постам: опубликовать, отклонить, это реклама, сменить тему, правка, вернуть.

Каждое решение — условный UPDATE: из двух модераторов на одной карточке сработает первый.
"""

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from vestnik.db.models import Post, PostStatus, Topic
from vestnik.pipeline.forbidden import PRIVATE as PRIVATE_NOTE
from vestnik.pipeline.forbidden import check as forbidden_check
from vestnik.pipeline.text import text_hash
from vestnik.publisher.render import compose
from vestnik.services import audit, learning, queue, search, settings

OPEN = (PostStatus.REVIEW, PostStatus.PREVIEW)
RETURNABLE = (PostStatus.REJECTED, PostStatus.DUPLICATE)


class AlreadyDecided(Exception):
    """Карточку уже обработали: повторное нажатие или другой модератор."""


class NotAllowed(Exception):
    """Действие сейчас невозможно; текст показываем модератору."""


def _claim(s: Session, post_id: int, allowed: tuple, new_status: str, by: int) -> Post:
    done = s.execute(
        update(Post)
        .where(Post.id == post_id, Post.status.in_(allowed))
        .values(status=new_status, decided_by=by)
    )
    if done.rowcount != 1:
        raise AlreadyDecided
    return s.get(Post, post_id, populate_existing=True)


def approve(s: Session, post_id: int, by: int) -> Post:
    if settings.get(s, "mode") == "dry_run":
        raise NotAllowed("Включён режим «только показ». Переключите режим, чтобы публиковать.")
    post = s.get(Post, post_id)
    if post and (post.topic is None or not post.topic.postable):
        raise NotAllowed("Сначала выберите тему.")
    post = _claim(s, post_id, OPEN, PostStatus.QUEUED, by)
    queue.enqueue(s, post)
    audit.record(s, by, "post.approve", post_id)
    return post


def reject(s: Session, post_id: int, by: int, reason: str = "отклонено модератором") -> Post:
    post = _claim(s, post_id, OPEN, PostStatus.REJECTED, by)
    if PRIVATE_NOTE in " ".join(post.reasons or []):
        post.erase()
        post.status, reason = PostStatus.FORBIDDEN, "обсуждение частного человека"
    post.stage, post.reasons = "модератор", [reason]
    audit.record(s, by, "post.reject", post_id, reason=reason)
    return post


def mark_ad(s: Session, post_id: int, by: int) -> Post:
    post = _claim(s, post_id, OPEN, PostStatus.REJECTED, by)
    post.stage, post.reasons = "реклама", ["модератор: это реклама"]
    learning.teach(s, post.raw_text, post.text_hash, True, by)
    audit.record(s, by, "post.ad", post_id)
    return post


def bring_back(s: Session, post_id: int, by: int, not_ad: bool = False) -> Post:
    """Из журнала отсеянного обратно на модерацию. Запрещённое вернуть нельзя: текста уже нет."""
    old = s.get(Post, post_id)
    was_ad = old is not None and old.stage == "реклама"
    post = _claim(s, post_id, RETURNABLE, PostStatus.REVIEW, by)
    post.duplicate_of = None
    if not_ad or was_ad:
        learning.teach(s, post.raw_text, post.text_hash, False, by)
    post.stage = "возвращено"
    audit.record(s, by, "post.return", post_id)
    return post


def set_topic(s: Session, post_id: int, topic_id: int, by: int) -> Post:
    topic = s.get(Topic, topic_id)
    if topic is None or not topic.postable:
        raise NotAllowed("В эту тему бот не пишет.")
    post = _claim_open(s, post_id)
    post.topic, post.confidence = topic, 100
    post.urgent = topic.urgent
    audit.record(s, by, "post.topic", post_id, topic=topic.key)
    return post


def edit_text(s: Session, post_id: int, new_text: str, by: int) -> Post:
    if (ban := forbidden_check(new_text)).never:
        raise NotAllowed(f"Такой текст публиковать нельзя: {ban.never}.")
    post = _claim_open(s, post_id)
    post.title, post.body = compose(new_text, full=True)
    audit.record(s, by, "post.edit", post_id)
    return post


def _claim_open(s: Session, post_id: int) -> Post:
    post = s.get(Post, post_id, populate_existing=True)
    if post is None or post.status not in OPEN:
        raise AlreadyDecided
    return post


def next_open(s: Session, after_id: int = 0) -> Post | None:
    q = select(Post).where(Post.status.in_(OPEN)).order_by(Post.urgent.desc(), Post.id)
    return s.scalar(q.where(Post.id > after_id).limit(1)) or s.scalar(q.limit(1))


def forget(s: Session, post_id: int, by: int) -> Post | None:
    """«Уберите пост про меня»: текст стираем, хеш оставляем, чтобы пост не пришёл снова."""
    post = s.get(Post, post_id)
    if post is None:
        return None
    post.text_hash = post.text_hash or text_hash(post.raw_text)
    post.status, post.stage, post.decided_by = PostStatus.REMOVED, "удалено по просьбе", by
    post.erase()
    post.reasons = []
    search.unindex(s, post_id)
    audit.record(s, by, "post.forget", post_id)
    return post
