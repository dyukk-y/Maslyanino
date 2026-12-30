"""Опрос источников: когда опрашивать, что сохранить, что делать с ошибками."""

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from vestnik.collectors.base import CollectError, LayoutChanged, RateLimited, RawPost
from vestnik.collectors.registry import Registry, next_cursor
from vestnik.db import Database
from vestnik.db.models import Post, Source, now

log = logging.getLogger(__name__)

MIN_INTERVAL, MAX_INTERVAL = 300, 6 * 3600
MAX_ERRORS = 5
VISIBLE = {"max": 10}  # сколько постов видно за один запрос


@dataclass
class PollResult:
    source_id: int
    new_posts: list[RawPost] = field(default_factory=list)
    first_time: bool = False
    error: str = ""
    paused: bool = False


def due_sources(s: Session) -> list[int]:
    return list(
        s.scalars(
            select(Source.id)
            .where(Source.enabled, Source.method != "bot", Source.next_poll_at <= now())
            .order_by(Source.next_poll_at)
        )
    )


def tune_interval(platform: str, times: list, current: int) -> int:
    """Опрашиваем так, чтобы между опросами набиралось не больше трети видимых постов."""
    times = sorted(times)[-10:]
    if len(times) < 2:
        return min(current * 2, MAX_INTERVAL) if not times else current
    span = (max(times[-1], now()) - times[0]).total_seconds()
    per_post = span / (len(times) - 1)
    return int(min(max(per_post * VISIBLE.get(platform, 10) / 3, MIN_INTERVAL), MAX_INTERVAL))


async def poll(db: Database, registry: Registry, source_id: int, limit: int = 20) -> PollResult:
    with db.session() as s:
        src = s.get(Source, source_id)
        platform, method, ext_id, cursor, proxy = src.platform, src.method, src.ext_id, src.cursor, src.proxy
        first, had_posts = not src.onboarded, src.had_posts
    result = PollResult(source_id, first_time=first)
    try:
        collector = registry.get(platform, method, proxy)
        posts = await collector.fetch_new(ext_id, cursor, limit)
        if not posts and had_posts:
            # пусто бывает и без новостей; проверяем, видна ли лента вообще
            if not await collector.fetch_new(ext_id, "", 1):
                raise LayoutChanged(
                    "раньше посты были, а теперь лента пустая: похоже, изменилась вёрстка или доступ"
                )
    except CollectError as e:
        return _failed(db, result, e)
    except Exception as e:  # один сломанный источник не должен останавливать остальные
        log.exception("источник %s", source_id)
        return _failed(db, result, CollectError(f"неожиданная ошибка: {type(e).__name__}"))

    with db.session() as s:
        src = s.get(Source, source_id)
        known = set(
            s.scalars(
                select(Post.ext_id).where(
                    Post.source_id == source_id, Post.ext_id.in_([p.ext_id for p in posts])
                )
            )
        )
        result.new_posts = [p for p in posts if p.ext_id not in known]
        src.error_count, src.last_error, src.last_ok_at = 0, "", now()
        src.had_posts = src.had_posts or bool(posts)
        if src.auto_interval:
            times = list(
                s.scalars(
                    select(Post.published_at)
                    .where(Post.source_id == source_id)
                    .order_by(Post.published_at.desc())
                    .limit(10)
                )
            )
            src.interval_s = tune_interval(
                platform, times + [p.published_at for p in result.new_posts], src.interval_s
            )
        src.next_poll_at = now() + timedelta(seconds=src.interval_s)
    return result


def commit_cursor(s: Session, source_id: int, posts: list[RawPost]) -> None:
    """Двигаем курсор только после того, как посты записаны: упали раньше — перечитаем."""
    src = s.get(Source, source_id)
    src.cursor = next_cursor(src.platform, posts, src.cursor)
    src.onboarded = True


def _failed(db: Database, result: PollResult, e: CollectError) -> PollResult:
    result.error = str(e)
    with db.session() as s:
        src = s.get(Source, result.source_id)
        src.error_count += 1
        src.last_error = result.error
        delay = min(src.interval_s * 2**src.error_count, MAX_INTERVAL)
        if isinstance(e, RateLimited):
            delay = max(delay, e.retry_after)
        src.next_poll_at = now() + timedelta(seconds=delay)
        if src.error_count >= MAX_ERRORS:
            src.enabled = False
            result.paused = True
    log.warning("источник %s: %s", result.source_id, result.error)
    return result
