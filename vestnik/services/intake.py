"""Приём постов: конвейер + запись в базу. Старое при подключении источника уходит только в поиск."""

import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vestnik.collectors.base import RawPost
from vestnik.collectors.links import find_links, parse_link
from vestnik.db import Database
from vestnik.db.models import Candidate, Post, PostStatus, Source, Topic, now
from vestnik.pipeline import forbidden
from vestnik.pipeline.dedup import Known, image_hash
from vestnik.pipeline.engine import Context, Decision, SourceRules, process
from vestnik.pipeline.forbidden import PRIVATE
from vestnik.pipeline.topics import Choice
from vestnik.publisher.render import compose
from vestnik.services import learning, queue, search, settings
from vestnik.services.polling import commit_cursor
from vestnik.services.topics import by_key

log = logging.getLogger(__name__)
FetchImage = Callable[[str, str], Awaitable[bytes | None]]  # ссылка, прокси источника
AskTopic = Callable[[str, dict[str, str]], Awaitable[Choice | None]]
LIVE = (PostStatus.ARCHIVED, PostStatus.PREVIEW, PostStatus.REVIEW, PostStatus.QUEUED, PostStatus.PUBLISHED)


def effective_mode(s: Session, source: Source | None) -> str:
    """Общий dry_run — предохранитель: пока он включён, режим источника не действует."""
    system = settings.get(s, "mode")
    if system == "dry_run" or source is None:
        return system
    return source.mode or system


def rules_for(source: Source) -> SourceRules:
    return SourceRules(
        ext_id=source.ext_id,
        platform=source.platform,
        is_local=source.is_local,
        trust=source.trust,
        stop_words=source.stop_words or [],
        topic_key=source.topic.key if source.topic else "",
        urgent_to_mixed=source.urgent_to_mixed,
    )


def is_gossipy(s: Session, source_id: int, batch: list[RawPost] = ()) -> bool:
    """Канал, где обсуждают людей: словами всего не перечислить, поэтому и остальное оттуда проверяет человек."""
    recent = list(
        s.scalars(select(Post.status).where(Post.source_id == source_id).order_by(Post.id.desc()).limit(100))
    )
    bad = recent.count(PostStatus.FORBIDDEN) + sum(bool(forbidden.check(p.text).never) for p in batch)
    return bad >= 3 and bad >= 0.1 * (len(recent) + len(batch))


def build_context(s: Session, source: Source | None, img: str = "") -> Context:
    since = now() - timedelta(days=settings.get(s, "duplicate_days"))
    rows = s.execute(
        select(Post.id, Post.text_hash, Post.norm_text, Post.image_hash)
        .where(Post.published_at >= since, Post.status.in_(LIVE))
        .order_by(Post.id)
    )
    month = now() - timedelta(days=30)

    def repeats(h: str) -> int:
        """Сколько раз этот же текст выходил раньше окна дублей или в других группах."""
        if not h:
            return 0
        q = select(func.count(Post.id)).where(
            Post.text_hash == h, Post.published_at >= month, Post.published_at < now() - timedelta(days=2)
        )
        return s.scalar(q) or 0

    return Context(
        source=rules_for(source) if source else SourceRules(),
        known=[Known(*r) for r in rows],
        repeats=repeats,
        labelled=lambda h: learning.label(s, h),
        learned=learning.weights(s),
        keywords={t.key: t.keywords for t in s.scalars(select(Topic).where(Topic.postable)) if t.keywords},
        image_hash=img,
        ad_reject=settings.get(s, "ad_reject_score"),
        ad_review=settings.get(s, "ad_review_score"),
        topic_min=settings.get(s, "topic_min_confidence"),
        dup_threshold=settings.get(s, "duplicate_similarity"),
    )


def save(
    s: Session, raw: RawPost, source: Source | None, d: Decision, *, archive: bool, img: str = ""
) -> Post:
    """Пишет пост и решает его судьбу с учётом режима."""
    post = Post(
        source_id=source.id if source else None,
        platform=raw.platform,
        ext_id=raw.ext_id,
        url=raw.url,
        published_at=raw.published_at,
        edited_at=raw.edited_at,
        is_ad=raw.is_ad,
        is_repost=raw.is_repost,
        is_pinned=raw.is_pinned,
        text_hash=d.text_hash,
        stage=d.stage,
        reasons=d.reasons,
        ad_score=d.ad_score,
        image_hash=img,
    )
    s.add(post)
    # старое сомнительное о людях никто проверять не будет, поэтому и хранить его незачем
    if d.status == "forbidden" or (archive and any(PRIVATE in r for r in d.reasons)):
        post.status = PostStatus.FORBIDDEN  # ни текста, ни картинок, ни ссылки
        post.url = ""
        s.flush()
        return post

    topic = by_key(s, d.topic) if d.topic else None
    if topic is None and d.topic:
        topic = by_key(s, "news")
    post.raw_text = raw.text
    post.norm_text = d.norm_text
    post.media = [{"kind": m.kind, "url": m.url, "title": m.title} for m in raw.media]
    post.topic = topic
    post.confidence = d.confidence
    post.urgent = d.urgent
    post.duplicate_of = d.duplicate_of
    post.title, post.body = compose(d.text, source.full_text if source else True)

    if d.status == "rejected":
        post.status = PostStatus.REJECTED
    elif d.status == "duplicate":
        post.status = PostStatus.DUPLICATE
    elif archive:
        # спорное старьё в поиск не попадает: его никто не проверит
        # но если неясна только тема, для поиска это не помеха
        fine = d.status == "ok" or (d.topic_unsure and len(d.reasons) == 1)
        post.status = PostStatus.ARCHIVED if fine else PostStatus.REJECTED
        post.stage = "архив" if fine else d.stage
    else:
        mode = effective_mode(s, source)
        if mode == "dry_run":
            post.status = PostStatus.PREVIEW
        elif mode == "review" or d.status == "review" or topic is None or not topic.postable:
            post.status = PostStatus.REVIEW
        else:
            post.status = PostStatus.QUEUED
    s.flush()
    if post.status == PostStatus.ARCHIVED:
        search.index(s, post)
    elif post.status == PostStatus.QUEUED:
        queue.enqueue(s, post)
    return post


def _note_candidates(s: Session, raw: RawPost) -> None:
    """Кого источники репостят и на кого ссылаются."""
    own = (raw.platform, raw.source_ext_id)
    found = set(find_links("\n".join([raw.text, raw.repost_of, *raw.links])))
    if link := parse_link(raw.repost_of):
        found.add(link)
    for platform, ext_id in found - {own}:
        if platform == "vk" and ext_id.lstrip("-").isdigit() and not ext_id.startswith("-"):
            continue  # личная страница
        if platform == "vk" and ext_id.startswith("id") and ext_id[2:].isdigit():
            continue
        if platform == "tg" and ext_id.endswith("bot"):
            continue
        if s.scalar(select(Source.id).where(Source.platform == platform, Source.ext_id == ext_id)):
            continue
        row = s.scalar(select(Candidate).where(Candidate.platform == platform, Candidate.ext_id == ext_id))
        if row:
            row.mentions += 1
            row.seen_at = now()
        else:
            host = {"vk": "https://vk.com/", "tg": "https://t.me/", "max": "https://max.ru/"}[platform]
            path = f"club{ext_id[1:]}" if ext_id.startswith("-") else ext_id
            s.add(Candidate(platform=platform, ext_id=ext_id, url=host + path))
            s.flush()


async def take(
    db: Database,
    source_id: int,
    posts: list[RawPost],
    first_time: bool,
    fetch_image: FetchImage | None = None,
    ask_topic: AskTopic | None = None,
) -> list[int]:
    """Обрабатывает новые посты источника от старых к новым. Возвращает ID сохранённых."""
    with db.session() as s:
        fresh_from = now() - timedelta(hours=settings.get(s, "fresh_hours"))
        limit = settings.get(s, "first_import_limit")
        gossipy = is_gossipy(s, source_id, posts)
        proxy = s.get(Source, source_id).proxy
    # закреп при подключении обычно старый, в группу его не берём
    fresh = [p for p in posts if p.published_at >= fresh_from and not (first_time and p.is_pinned)]
    allowed = {p.ext_id for p in fresh}
    saved, let_out = [], 0
    if first_time:
        # с конца: в группу попадут самые свежие из прошедших фильтры
        posts = sorted(posts, key=lambda p: p.published_at, reverse=True)
    for raw in posts:
        img = await _hash_first_photo(raw, fetch_image, proxy)
        hint = await _topic_hint(db, source_id, raw, img, ask_topic) if raw.ext_id in allowed else None
        # разбор и запись идут без ожиданий между ними: иначе один пост с двух площадок вышел бы дважды
        with db.session() as s:
            source = s.get(Source, source_id)
            if s.scalar(select(Post.id).where(Post.source_id == source_id, Post.ext_id == raw.ext_id)):
                continue
            ctx = build_context(s, source, img)
            ctx.hint, ctx.gossipy = hint, gossipy
            decision = process(raw, ctx)
            archive = raw.ext_id not in allowed or (first_time and let_out >= limit)
            post = save(s, raw, source, decision, archive=archive, img=img)
            if not archive and decision.status in ("ok", "review"):
                let_out += 1
            if decision.status != "forbidden":
                _note_candidates(s, raw)
            commit_cursor(s, source_id, [raw] if not first_time else [])
            saved.append(post.id)
    with db.session() as s:
        commit_cursor(s, source_id, posts)
    return saved


async def _topic_hint(
    db: Database, source_id: int, raw: RawPost, img: str, ask: AskTopic | None
) -> Choice | None:
    """Спрашивает модель, только если тема — единственное, что мешает посту выйти."""
    if ask is None:
        return None
    with db.session() as s:
        d = process(raw, build_context(s, s.get(Source, source_id), img))
        if not d.topic_unsure or len(d.reasons) != 1:
            return None
        names = {t.key: t.title for t in s.scalars(select(Topic).where(Topic.postable))}
    return await ask(d.text, names)


async def _hash_first_photo(raw: RawPost, fetch_image: FetchImage | None, proxy: str) -> str:
    url = next((m.url for m in raw.media if m.kind == "photo" and m.url), "")
    if not url or fetch_image is None:
        return ""
    data = await fetch_image(url, proxy)
    return image_hash(data) if data else ""
