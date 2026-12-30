"""Сборка и работа бота: опрос источников, публикация, обслуживание."""

import asyncio
import logging
from datetime import datetime, timedelta

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats
from aiogram.utils.token import TokenValidationError
from sqlalchemy import func, select

from vestnik.bot.context import App
from vestnik.bot.ui import btn, e
from vestnik.collectors.base import CollectError
from vestnik.collectors.registry import Registry
from vestnik.config import TZ, Env
from vestnik.db import Database
from vestnik.db.models import Post, PostStatus, Publication, PubState, Source, now
from vestnik.pipeline.clean import clean
from vestnik.pipeline.forbidden import PRIVATE
from vestnik.pipeline.text import text_hash
from vestnik.publisher import sender
from vestnik.services import backup, intake, optional, polling, queue, settings
from vestnik.services.topics import ensure_defaults

log = logging.getLogger(__name__)
POLL_EVERY, PUBLISH_EVERY, CARE_EVERY = 20, 10, 300
REVIEW_NOTE_EVERY = timedelta(minutes=30)
KEEP_REJECTED = timedelta(days=30)
KEEP_PRIVATE = timedelta(days=3)


def make_bot(env: Env) -> Bot | None:
    token = env.bot_token.get_secret_value()
    session = AiohttpSession(proxy=env.telegram_proxy or None)
    if env.telegram_api_base:
        session.api = TelegramAPIServer.from_base(env.telegram_api_base)
    try:
        return Bot(token, session=session, default=DefaultBotProperties(link_preview_is_disabled=True))
    except TokenValidationError:
        return None


def make_app(env: Env, bot: Bot | None = None, registry: Registry | None = None) -> App:
    db = Database(env.db_path).migrate()
    with db.session() as s:
        ensure_defaults(s)
    registry = registry or Registry(env.vk_service_key.get_secret_value(), env.vk_api_version)
    return App(bot or make_bot(env), db, registry, env)


def make_dispatcher(app: App) -> Dispatcher:
    from vestnik.bot import routers

    # сообщения одного человека обрабатываем по очереди: альбом приходит пачкой
    dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation(), app=app)
    dp.include_routers(*routers())
    return dp


# --- опрос источников ---


async def poll_once(app: App) -> int:
    """Опрашивает все источники, которым пора. Площадки — параллельно, внутри площадки — по очереди."""
    with app.db.session() as s:
        by_platform: dict[str, list[int]] = {}
        for sid in polling.due_sources(s):
            by_platform.setdefault(s.get(Source, sid).platform, []).append(sid)

    async def run(ids: list[int]) -> int:
        total = 0
        for sid in ids:
            try:
                total += await poll_source(app, sid)
            except Exception:
                log.exception("источник %s", sid)
        return total

    return sum(await asyncio.gather(*(run(ids) for ids in by_platform.values())))


async def poll_source(app: App, source_id: int) -> int:
    result = await polling.poll(app.db, app.registry, source_id)
    if result.error:
        with app.db.session() as s:
            title = s.get(Source, source_id).title
        if result.paused:
            await app.alert(
                f"Источник «{title}» остановлен после {polling.MAX_ERRORS} ошибок подряд: {result.error}"
            )
        return 0
    saved = await intake.take(
        app.db, source_id, result.new_posts, result.first_time, app.fetch_image, app.ask_topic
    )
    if saved:
        app.wake.set()
        await _refresh_marks(app, saved)
        await _show_urgent(app, saved)
    return len(saved)


async def _refresh_marks(app: App, saved: list[int]) -> None:
    with app.db.session() as s:
        q = select(Post.duplicate_of).where(
            Post.id.in_(saved), Post.status == PostStatus.DUPLICATE, Post.duplicate_of.is_not(None)
        )
        originals = set(s.scalars(q))
    for pid in originals:
        await sender.refresh_mark(app.bot, app.db, pid, app.env.group_id)


async def _show_urgent(app: App, saved: list[int]) -> None:
    with app.db.session() as s:
        urgent = [
            (p.id, p.title)
            for p in s.scalars(
                select(Post).where(Post.id.in_(saved), Post.urgent, Post.status == PostStatus.REVIEW)
            )
        ]
    for pid, title in urgent:
        markup = _keyboard([[btn("Открыть", "mcard", pid)]])
        await app.tell_staff("posts.decide", f"🚨 Срочное ждёт решения: {e(title[:150])}", markup)


def _keyboard(rows):
    from aiogram.types import InlineKeyboardMarkup

    return InlineKeyboardMarkup(inline_keyboard=rows)


# --- публикация ---


async def publish_once(app: App) -> bool:
    """Отправляет не больше одного поста. True — что-то вышло."""
    with app.db.session() as s:
        pub = queue.next_to_send(s)
        pub_id = pub.id if pub else None
    if pub_id is None:
        return False
    sent = await sender.publish(app.bot, app.db, pub_id, app.env.group_id, app.fetch_image)
    if sent.alert:
        await app.alert(sent.alert, "queue")
    if sent.ok:
        from vestnik.services import subscriptions

        with app.db.session() as s:
            subscriptions.on_published(s, sent.post_id)
    return sent.ok


# --- обслуживание ---


async def watch_sources(app: App, limit: int = 10) -> None:
    """48 часов следим, не изменён и не удалён ли исходный пост."""
    with app.db.session() as s:
        since = now() - timedelta(hours=settings.get(s, "watch_hours"))
        rows = s.scalars(
            select(Post)
            .join(Publication, Publication.post_id == Post.id)
            .join(Source, Source.id == Post.source_id)
            .where(
                Publication.state == PubState.SENT,
                Publication.sent_at >= since,
                Post.source_state == "ok",
                Source.method != "bot",
                (Post.checked_at.is_(None)) | (Post.checked_at < now() - timedelta(hours=3)),
            )
            .limit(limit)
        )
        todo = [
            (
                p.id,
                p.title,
                p.ext_id,
                p.text_hash,
                p.source.platform,
                p.source.method,
                p.source.ext_id,
                p.source.proxy,
            )
            for p in rows
        ]
    for pid, title, ext_id, old_hash, platform, method, src_id, proxy in todo:
        try:
            raw = await app.registry.get(platform, method, proxy).fetch_one(src_id, ext_id)
        except CollectError as err:
            log.info("пост %s не проверен: %s", pid, err)
            state = "ok"
        else:
            if raw is None:
                state = "deleted"
            else:
                state = (
                    "ok"
                    if (text_hash(clean(raw.text, (platform, src_id))) or old_hash) == old_hash
                    else "edited"
                )
        with app.db.session() as s:
            post = s.get(Post, pid)
            post.checked_at, post.source_state = now(), state
        if state != "ok":
            what = "удалён" if state == "deleted" else "изменён"
            markup = _keyboard([[btn("🗑 Убрать из группы", "fgo", pid)]])
            await app.tell_staff("posts.decide", f"⚠️ Исходный пост №{pid} {what}: {e(title[:120])}", markup)


async def remind_moderators(app: App) -> None:
    global _last_note
    with app.db.session() as s:
        waiting = s.scalar(select(func.count(Post.id)).where(Post.status == PostStatus.REVIEW))
        fresh = s.scalar(
            select(func.count(Post.id)).where(Post.status == PostStatus.REVIEW, Post.created_at >= _last_note)
        )
    if waiting and fresh and now() - _last_note >= REVIEW_NOTE_EVERY and not queue.is_night(now(), 23, 7):
        _last_note = now()
        await app.tell_staff(
            "posts.decide", f"📝 Ждут решения: {waiting}", _keyboard([[btn("Открыть", "mod")]])
        )


_last_note = now() - REVIEW_NOTE_EVERY


def forget_old(app: App) -> None:
    """Тексты отсеянного держим месяц: этого хватает, чтобы заметить ошибку фильтра."""
    with app.db.session() as s:
        old = s.scalars(
            select(Post).where(
                Post.status.in_((PostStatus.REJECTED, PostStatus.DUPLICATE)),
                Post.created_at < now() - KEEP_REJECTED,
                Post.raw_text != "",
            )
        )
        for p in old:
            title = p.title
            p.erase()
            p.title = title
        # сомнительное о людях, на которое три дня никто не ответил, стираем совсем
        waiting = select(Post).where(
            Post.status.in_((PostStatus.REVIEW, PostStatus.PREVIEW)), Post.created_at < now() - KEEP_PRIVATE
        )
        for p in s.scalars(waiting):
            if any(PRIVATE in r for r in p.reasons or []):
                p.erase()
                p.status, p.stage = PostStatus.FORBIDDEN, "запрещено"


async def care(app: App) -> None:
    from vestnik.services import adrequests, listings, subscriptions

    jobs = [
        watch_sources,
        optional.max_channels,
        remind_moderators,
        adrequests.remind,
        listings.expire,
        subscriptions.deliver,
        subscriptions.digests,
    ]
    for job in jobs:
        try:
            await job(app)
        except Exception as err:
            log.exception("обслуживание: %s", job.__name__)
            await app.alert(
                f"Сбой в обслуживании ({job.__name__}): {type(err).__name__}. Подробности в журнале.",
                "backup",
            )
    if datetime.now(TZ).hour >= 4 and not backup.made_today(app.env):
        await asyncio.to_thread(backup.make, app.env)
        forget_old(app)


# --- процесс ---


async def _loop(
    app: App, stop: asyncio.Event, name: str, every: float, job, wake: asyncio.Event | None = None
) -> None:
    failures = 0
    while not stop.is_set():
        try:
            again = await job(app)
            failures = 0
        except Exception as err:
            log.exception("цикл «%s»", name)
            again, failures = False, failures + 1
            if failures == 3:
                await app.alert(
                    f"Цикл «{name}» падает: {type(err).__name__}. Подробности в журнале.", "backup"
                )
        if again and name == "публикация":
            await asyncio.sleep(1.1)  # не больше поста в секунду
            continue
        waits = [asyncio.create_task(stop.wait())] + ([asyncio.create_task(wake.wait())] if wake else [])
        await asyncio.wait(waits, timeout=every, return_when=asyncio.FIRST_COMPLETED)
        for w in waits:
            w.cancel()
        if wake:
            wake.clear()


async def main(env: Env) -> None:
    app = make_app(env)
    if app.bot is None:
        raise SystemExit(
            "BOT_TOKEN пустой или неверный. Заполните .env (см. .env.example) и запустите: python -m vestnik doctor"
        )
    if not env.owner_id:
        log.warning("OWNER_ID пустой: пульт недоступен. Напишите боту /id и впишите число в .env")
    me = await app.bot.me()
    app.username = me.username or ""
    with app.db.session() as s:
        stuck = queue.recover(s)
    if stuck:
        await app.alert(
            f"Бот был остановлен во время отправки. Проверьте, вышли ли посты: {len(stuck)}. Пульт → Очередь.",
            "queue",
        )
    await _set_commands(app.bot)
    await optional.attach(app)
    dp = make_dispatcher(app)
    stop = asyncio.Event()
    tasks = [
        asyncio.create_task(_loop(app, stop, "опрос", POLL_EVERY, poll_once)),
        asyncio.create_task(_loop(app, stop, "публикация", PUBLISH_EVERY, publish_once, app.wake)),
        asyncio.create_task(_loop(app, stop, "обслуживание", CARE_EVERY, care)),
    ]
    log.info("бот @%s запущен", app.username)
    try:
        await dp.start_polling(app.bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        # даём закончить начатую отправку, чтобы не оставлять записей в неясном состоянии
        stop.set()
        await asyncio.wait(tasks, timeout=30)
        for t in tasks:
            t.cancel()
        await optional.detach(app)
        await app.registry.close()
        app.db.close()
        log.info("бот остановлен")


async def _set_commands(bot: Bot) -> None:
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Меню"),
            BotCommand(command="help", description="Помощь"),
            BotCommand(command="id", description="Мой ID"),
        ],
        BotCommandScopeAllPrivateChats(),
    )
    await bot.set_my_commands(
        [BotCommand(command="report", description="Пожаловаться на сообщение")],
        BotCommandScopeAllGroupChats(),
    )
