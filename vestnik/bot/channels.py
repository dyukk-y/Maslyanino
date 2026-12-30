"""Второй способ чтения Telegram: бот добавлен в канал админом и получает посты напрямую."""

import asyncio

from aiogram import F, Router
from aiogram.types import ChatMemberUpdated, Message
from sqlalchemy import select

from vestnik.bot.context import App
from vestnik.collectors.base import Media, RawPost
from vestnik.db.models import Post, Source
from vestnik.services.intake import take

router = Router(name="channels")
_albums: dict[str, list[Message]] = {}
ALBUM_WAIT = 2.0


def _find(s, chat) -> Source | None:
    ids = [str(chat.id)] + ([chat.username.lower()] if chat.username else [])
    return s.scalar(select(Source).where(Source.platform == "tg", Source.ext_id.in_(ids)))


@router.my_chat_member(F.chat.type == "channel")
async def added(event: ChatMemberUpdated, app: App) -> None:
    """Источник появляется, только если бота добавил человек из команды."""
    if event.new_chat_member.status != "administrator" or not app.can(event.from_user.id, "sources"):
        return
    chat = event.chat
    with app.db.session() as s:
        src = _find(s, chat)
        if src is None:
            name = chat.username.lower() if chat.username else str(chat.id)
            url = (
                f"https://t.me/{name}"
                if chat.username
                else f"https://t.me/c/{str(chat.id).removeprefix('-100')}"
            )
            src = Source(
                platform="tg", ext_id=name, url=url, title=chat.title or name, method="bot", onboarded=True
            )
            s.add(src)
        else:
            src.method, src.enabled, src.error_count, src.last_error = "bot", True, 0, ""
        title = src.title
    await app.tell(
        event.from_user.id,
        f"Канал «{title}» подключён напрямую: новые посты приходят сразу. Настроить: /admin → Источники.",
    )


def to_raw(messages: list[Message], source: Source) -> RawPost:
    first = messages[0]
    text = next((m.text or m.caption for m in messages if m.text or m.caption), "") or ""
    links = [
        x.url
        for m in messages
        for x in (m.entities or m.caption_entities or [])
        if x.type == "text_link" and x.url
    ]
    media = [Media("photo", f"tg:{m.photo[-1].file_id}") for m in messages if m.photo]
    media += [Media("video") for m in messages if m.video] + [
        Media("poll", title=m.poll.question) for m in messages if m.poll
    ]
    return RawPost(
        platform="tg",
        source_ext_id=source.ext_id,
        ext_id=str(first.message_id),
        url=f"{source.url}/{first.message_id}",
        published_at=first.date,
        text=text,
        links=links,
        media=media,
        is_repost=first.forward_origin is not None,
    )


@router.channel_post()
async def new_post(message: Message, app: App) -> None:
    if message.media_group_id:
        # альбом приходит отдельными сообщениями: собираем их вместе
        bucket = _albums.setdefault(message.media_group_id, [])
        bucket.append(message)
        if len(bucket) > 1:
            return
        await asyncio.sleep(ALBUM_WAIT)
        messages = sorted(_albums.pop(message.media_group_id), key=lambda m: m.message_id)
    else:
        messages = [message]
    with app.db.session() as s:
        src = _find(s, message.chat)
        if src is None or not src.enabled or src.method != "bot":
            return
        raw, sid = to_raw(messages, src), src.id
    await take(app.db, sid, [raw], first_time=False, fetch_image=app.fetch_image)
    app.wake.set()


@router.edited_channel_post()
async def edited(message: Message, app: App) -> None:
    with app.db.session() as s:
        src = _find(s, message.chat)
        post = src and s.scalar(
            select(Post).where(Post.source_id == src.id, Post.ext_id == str(message.message_id))
        )
        if not post or post.source_state != "ok" or post.status not in ("published", "queued"):
            return
        post.source_state = "edited"
        title, pid = post.title, post.id
    await app.alert(
        f"Исходный пост №{pid} изменён: «{title[:80]}». Проверьте, верен ли вышедший текст.", "posts.decide"
    )
