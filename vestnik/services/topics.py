"""Темы группы: стартовый набор, вид темы, пометка источника."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vestnik.db.models import Post, PostStatus, Source, Topic
from vestnik.pipeline.topics import BY_KEY, TOPICS
from vestnik.publisher.render import Mark


def ensure_defaults(s: Session) -> None:
    """Стартовый набор создаётся один раз: удалённые владельцем темы не возвращаются."""
    if s.scalar(select(func.count(Topic.id))):
        return
    for i, t in enumerate(TOPICS):
        s.add(
            Topic(key=t.key, title=t.title, postable=t.postable, closed=t.closed, urgent=t.urgent, position=i)
        )
    s.flush()


def by_key(s: Session, key: str) -> Topic | None:
    return s.scalar(select(Topic).where(Topic.key == key))


def pinned_sources(s: Session, topic_id: int) -> list[Source]:
    return list(s.scalars(select(Source).where(Source.topic_id == topic_id)))


def is_single(s: Session, topic: Topic) -> bool:
    """Тема одного сообщества. Вручную выбранный вид сильнее автоматического."""
    if topic.kind != "auto":
        return topic.kind == "single"
    # сборная тема и тема с ключевыми словами получают посты и от других источников
    if topic.key in BY_KEY or topic.keywords:
        return False
    return len(pinned_sources(s, topic.id)) == 1


def marks_for(s: Session, post: Post) -> list[Mark]:
    """Пометка источника: пусто в теме одного сообщества и у постов жителей."""
    if post.source_id is None or post.topic is None or is_single(s, post.topic):
        return []
    marks = [Mark(post.platform, post.source.title or post.source.ext_id, post.url or post.source.url)]
    twins = s.scalars(
        select(Post)
        .where(Post.duplicate_of == post.id, Post.status == PostStatus.DUPLICATE)
        .order_by(Post.id)
    )
    marks += [
        Mark(p.platform, p.source.title or p.source.ext_id, p.url or p.source.url) for p in twins if p.source
    ]
    return marks


def create_own(s: Session, title: str) -> Topic:
    """Новая тема владельца. Пока в ней один источник, посты идут без пометки."""
    last = s.scalar(select(func.max(Topic.id))) or 0
    pos = s.scalar(select(func.max(Topic.position))) or 0
    topic = Topic(key=f"own{last + 1}", title=title.strip()[:128], position=pos + 1)
    s.add(topic)
    s.flush()
    return topic


def postable(s: Session) -> list[Topic]:
    return list(s.scalars(select(Topic).where(Topic.postable).order_by(Topic.position)))
