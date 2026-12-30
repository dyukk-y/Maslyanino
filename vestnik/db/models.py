"""Таблицы бота."""

from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, Text, TypeDecorator, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def now() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator):
    """SQLite не хранит часовой пояс: пишем UTC, читаем с поясом."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("время без часового пояса")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=UTC) if value is not None else None


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON, list: JSON, datetime: UTCDateTime, str: Text}


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    MODERATOR = "moderator"
    EDITOR = "editor"
    USER = "user"


class PostStatus(StrEnum):
    ARCHIVED = "archived"  # старое при подключении источника: только для поиска
    REJECTED = "rejected"  # реклама, мусор, не местное
    FORBIDDEN = "forbidden"  # запрещено всегда; текста в базе нет
    DUPLICATE = "duplicate"
    PREVIEW = "preview"  # dry_run: вышло бы, но режим не включён
    REVIEW = "review"  # ждёт модератора
    QUEUED = "queued"
    PUBLISHED = "published"
    REMOVED = "removed"


class PubState(StrEnum):
    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    UNCERTAIN = "uncertain"  # упали посреди отправки: повторять нельзя, решает человек
    FAILED = "failed"
    CANCELLED = "cancelled"


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(default="")
    role: Mapped[str] = mapped_column(String(16), default=Role.USER)
    blocked: Mapped[bool] = mapped_column(default=False)
    digest: Mapped[str] = mapped_column(String(8), default="off")  # off / morning / evening
    digest_sent_on: Mapped[str] = mapped_column(String(10), default="")
    quiet_from: Mapped[int] = mapped_column(default=23)
    quiet_to: Mapped[int] = mapped_column(default=7)
    created_at: Mapped[datetime] = mapped_column(default=now)


class Topic(Base):
    __tablename__ = "topics"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(48), unique=True)
    title: Mapped[str]
    thread_id: Mapped[int | None]
    kind: Mapped[str] = mapped_column(String(8), default="auto")  # auto / mixed / single
    postable: Mapped[bool] = mapped_column(default=True)
    closed: Mapped[bool] = mapped_column(default=False)
    urgent: Mapped[bool] = mapped_column(default=False)
    keywords: Mapped[list] = mapped_column(JSON, default=list)
    position: Mapped[int] = mapped_column(default=100)
    pinned_message_id: Mapped[int | None]
    broken: Mapped[str] = mapped_column(default="")  # почему в тему нельзя писать
    sources: Mapped[list["Source"]] = relationship(back_populates="topic")


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("platform", "ext_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(String(4))  # vk / tg / max
    ext_id: Mapped[str] = mapped_column(String(128))
    method: Mapped[str] = mapped_column(String(12), default="web")  # api / web / bot / telethon
    url: Mapped[str]
    title: Mapped[str] = mapped_column(default="")
    enabled: Mapped[bool] = mapped_column(default=True)
    mode: Mapped[str] = mapped_column(String(8), default="")  # пусто = как у всей системы
    trust: Mapped[int] = mapped_column(default=1)  # 0 низкое, 1 обычное, 2 высокое
    is_local: Mapped[bool] = mapped_column(default=True)
    stop_words: Mapped[list] = mapped_column(JSON, default=list)
    take_photos: Mapped[bool] = mapped_column(default=True)
    full_text: Mapped[bool] = mapped_column(default=False)
    urgent_to_mixed: Mapped[bool] = mapped_column(default=True)
    topic_id: Mapped[int | None] = mapped_column(ForeignKey("topics.id", ondelete="SET NULL"))
    proxy: Mapped[str] = mapped_column(default="")
    interval_s: Mapped[int] = mapped_column(default=900)
    auto_interval: Mapped[bool] = mapped_column(default=True)
    cursor: Mapped[str] = mapped_column(default="")
    onboarded: Mapped[bool] = mapped_column(default=False)
    had_posts: Mapped[bool] = mapped_column(default=False)
    error_count: Mapped[int] = mapped_column(default=0)
    last_error: Mapped[str] = mapped_column(default="")
    last_ok_at: Mapped[datetime | None]
    next_poll_at: Mapped[datetime] = mapped_column(default=now)
    created_at: Mapped[datetime] = mapped_column(default=now)
    topic: Mapped[Topic | None] = relationship(back_populates="sources")


class Post(Base):
    __tablename__ = "posts"
    __table_args__ = (
        UniqueConstraint("source_id", "ext_id"),
        Index("ix_posts_status_created", "status", "created_at"),
        Index("ix_posts_text_hash", "text_hash"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id", ondelete="SET NULL"))
    author_id: Mapped[int | None]  # житель, приславший новость или объявление; виден только модератору
    platform: Mapped[str] = mapped_column(String(4))
    ext_id: Mapped[str] = mapped_column(String(128))
    url: Mapped[str] = mapped_column(default="")
    published_at: Mapped[datetime]
    edited_at: Mapped[datetime | None]
    raw_text: Mapped[str] = mapped_column(default="")
    title: Mapped[str] = mapped_column(default="")
    body: Mapped[str] = mapped_column(default="")
    media: Mapped[list] = mapped_column(JSON, default=list)
    is_ad: Mapped[bool] = mapped_column(default=False)
    is_repost: Mapped[bool] = mapped_column(default=False)
    is_pinned: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(String(12), default=PostStatus.REVIEW)
    stage: Mapped[str] = mapped_column(String(16), default="")  # на каком шаге решено
    reasons: Mapped[list] = mapped_column(JSON, default=list)
    ad_score: Mapped[int] = mapped_column(default=0)
    confidence: Mapped[int] = mapped_column(default=0)
    urgent: Mapped[bool] = mapped_column(default=False)
    topic_id: Mapped[int | None] = mapped_column(ForeignKey("topics.id", ondelete="SET NULL"))
    text_hash: Mapped[str] = mapped_column(String(64), default="")
    norm_text: Mapped[str] = mapped_column(default="")
    image_hash: Mapped[str] = mapped_column(String(32), default="")
    duplicate_of: Mapped[int | None] = mapped_column(ForeignKey("posts.id", ondelete="SET NULL"))
    decided_by: Mapped[int | None]
    source_state: Mapped[str] = mapped_column(String(12), default="ok")  # ok / edited / deleted
    checked_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=now)
    source: Mapped[Source | None] = relationship()
    topic: Mapped[Topic | None] = relationship()

    def erase(self) -> None:
        """Стирает содержимое. Остаётся хеш, чтобы тот же текст узнать снова."""
        self.raw_text = self.title = self.body = self.norm_text = self.url = self.image_hash = ""
        self.media = []


class Publication(Base):
    __tablename__ = "publications"
    id: Mapped[int] = mapped_column(primary_key=True)
    # unique: одна запись не может встать в очередь дважды
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="CASCADE"), unique=True)
    state: Mapped[str] = mapped_column(String(12), default=PubState.QUEUED, index=True)
    position: Mapped[int] = mapped_column(default=0)
    not_before: Mapped[datetime] = mapped_column(default=now)
    attempts: Mapped[int] = mapped_column(default=0)
    thread_id: Mapped[int | None]
    message_ids: Mapped[list] = mapped_column(JSON, default=list)
    with_media: Mapped[bool] = mapped_column(default=False)
    error: Mapped[str] = mapped_column(default="")
    sent_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=now)
    post: Mapped[Post] = relationship()


class Candidate(Base):
    __tablename__ = "candidates"
    __table_args__ = (UniqueConstraint("platform", "ext_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(String(4))
    ext_id: Mapped[str] = mapped_column(String(128))
    url: Mapped[str]
    mentions: Mapped[int] = mapped_column(default=1)
    status: Mapped[str] = mapped_column(String(8), default="new")  # new / added / hidden
    seen_at: Mapped[datetime] = mapped_column(default=now)


class LearnedPhrase(Base):
    """Веса слов, накопленные кнопками «это реклама» / «это не реклама»."""

    __tablename__ = "learned_phrases"
    phrase: Mapped[str] = mapped_column(String(96), primary_key=True)
    ad: Mapped[int] = mapped_column(default=0)
    ok: Mapped[int] = mapped_column(default=0)


class LabelledText(Base):
    """Решение модератора по точному тексту: сильнее любых правил."""

    __tablename__ = "labelled_texts"
    text_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    is_ad: Mapped[bool]
    by: Mapped[int]
    at: Mapped[datetime] = mapped_column(default=now)


class ActionLog(Base):
    __tablename__ = "action_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int]  # 0 — сам бот
    action: Mapped[str] = mapped_column(String(32))
    target: Mapped[str] = mapped_column(default="")
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    undone: Mapped[bool] = mapped_column(default=False)
    at: Mapped[datetime] = mapped_column(default=now, index=True)


class AdRequest(Base):
    __tablename__ = "ad_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(index=True)
    subject: Mapped[str]
    text: Mapped[str]
    photos: Mapped[list] = mapped_column(JSON, default=list)
    dates: Mapped[str] = mapped_column(default="")
    contact: Mapped[str] = mapped_column(default="")
    status: Mapped[str] = mapped_column(String(12), default="new")  # new / work / clarify / rejected / done
    admin_id: Mapped[int | None]
    reason: Mapped[str] = mapped_column(default="")
    reminded_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)


class Listing(Base):
    __tablename__ = "listings"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(index=True)
    post_id: Mapped[int | None] = mapped_column(ForeignKey("posts.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(16))
    text: Mapped[str]
    photos: Mapped[list] = mapped_column(JSON, default=list)
    price: Mapped[str] = mapped_column(default="")
    place: Mapped[str] = mapped_column(default="")
    contact: Mapped[str] = mapped_column(default="")
    status: Mapped[str] = mapped_column(
        String(12), default="review"
    )  # review / active / closed / expired / rejected
    bumped_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]
    reminded: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=now)


class Subscription(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (UniqueConstraint("user_id", "kind", "value"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(index=True)
    kind: Mapped[str] = mapped_column(String(8))  # topic / word
    value: Mapped[str] = mapped_column(String(64))


class Notice(Base):
    """Личные уведомления по подпискам, отложенные до конца тихих часов."""

    __tablename__ = "notices"
    __table_args__ = (UniqueConstraint("user_id", "post_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id", ondelete="CASCADE"))
    not_before: Mapped[datetime] = mapped_column(default=now)
    sent_at: Mapped[datetime | None]


class DirectoryEntry(Base):
    __tablename__ = "directory"
    id: Mapped[int] = mapped_column(primary_key=True)
    section: Mapped[str] = mapped_column(String(32))
    name: Mapped[str]
    phone: Mapped[str] = mapped_column(default="")
    details: Mapped[str] = mapped_column(default="")
    url: Mapped[str] = mapped_column(default="")
    checked_on: Mapped[str] = mapped_column(String(10), default="")
    position: Mapped[int] = mapped_column(default=100)


class ChatMember(Base):
    __tablename__ = "chat_members"
    user_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    joined_at: Mapped[datetime] = mapped_column(default=now)
    verified: Mapped[bool] = mapped_column(default=False)
    left_at: Mapped[datetime | None]


class Penalty(Base):
    __tablename__ = "penalties"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(index=True)
    kind: Mapped[str] = mapped_column(String(8))  # warn / mute / ban
    reason: Mapped[str] = mapped_column(default="")
    until: Mapped[datetime | None]
    revoked: Mapped[bool] = mapped_column(default=False)
    at: Mapped[datetime] = mapped_column(default=now)


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (UniqueConstraint("message_id", "reporter_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int]
    thread_id: Mapped[int | None]
    offender_id: Mapped[int]
    reporter_id: Mapped[int]
    excerpt: Mapped[str] = mapped_column(default="")
    status: Mapped[str] = mapped_column(String(8), default="new")  # new / done
    decided_by: Mapped[int | None]
    at: Mapped[datetime] = mapped_column(default=now)
