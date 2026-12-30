"""Отправка в группу. Запись помечается «отправляется» до запроса, поэтому падение не приведёт к повтору."""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramMigrateToChat,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.types import BufferedInputFile, InputMediaPhoto, LinkPreviewOptions

from vestnik.db import Database
from vestnik.db.models import Post, PostStatus, Publication, PubState, now
from vestnik.publisher.render import render
from vestnik.services import audit, queue, search, settings
from vestnik.services.topics import marks_for

log = logging.getLogger(__name__)
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
MAX_PHOTOS = 10
FetchImage = Callable[[str, str], Awaitable[bytes | None]]  # ссылка, прокси источника


@dataclass(slots=True)
class Sent:
    ok: bool
    alert: str = ""  # что сообщить админу
    post_id: int = 0


def group_id(s, fallback: int) -> int:
    return settings.get(s, "group_id") or fallback


def _no_rights(e: TelegramAPIError) -> bool:
    text = str(e).lower()
    return isinstance(e, TelegramForbiddenError) or any(
        x in text
        for x in (
            "not enough rights",
            "chat not found",
            "chat_write_forbidden",
            "have no rights",
            "need administrator",
        )
    )


def _topic_gone(e: TelegramAPIError) -> bool:
    text = str(e).lower().replace("_", " ")
    return any(x in text for x in ("thread not found", "topic deleted", "topic closed", "topic id invalid"))


async def publish(
    bot: Bot, db: Database, pub_id: int, fallback_group: int, fetch_image: FetchImage | None = None
) -> Sent:
    with db.session() as s:
        if not queue.claim(s, pub_id):
            return Sent(False)
        pub = s.get(Publication, pub_id, populate_existing=True)
        post = pub.post
        chat = group_id(s, fallback_group)
        topic = post.topic
        if not chat or topic is None or not topic.thread_id:
            why = (
                "не привязана группа" if not chat else "тема не создана в группе: выполните /setup или /bind"
            )
            _back_to_review(pub, why)
            return Sent(False, f"Пост №{post.id} не вышел: {why}.", post.id)
        thread, topic_id, topic_title = topic.thread_id, topic.id, topic.title
        photos, proxy = _photos(post), post.source.proxy if post.source else ""
        title, body, marks, post_id = post.title, post.body, marks_for(s, post), post.id

    files = []
    for ref in photos:
        if ref.startswith("tg:"):
            files.append(ref[3:])  # фото жителя уже лежит в Telegram
        elif fetch_image and (data := await fetch_image(ref, proxy)):
            files.append(BufferedInputFile(data, "photo.jpg"))

    try:
        try:
            ids = await _send(bot, chat, thread, render(title, body, marks, bool(files)), files)
        except TelegramBadRequest as e:
            if not files or _no_rights(e) or _topic_gone(e):
                raise
            log.warning("пост %s: фото не принято (%s), отправляю без него", post_id, e)
            files = []
            ids = await _send(bot, chat, thread, render(title, body, marks), files)
    except TelegramRetryAfter as e:
        _update(db, pub_id, state=PubState.QUEUED, not_before=now() + timedelta(seconds=e.retry_after + 1))
        return Sent(False, post_id=post_id)
    except TelegramMigrateToChat as e:
        with db.session() as s:
            settings.put(s, "group_id", e.migrate_to_chat_id)
        _update(db, pub_id, state=PubState.QUEUED)
        return Sent(False, "Группа стала супергруппой, новый ID сохранён.", post_id)
    except TelegramAPIError as e:
        return _failed(db, pub_id, topic_id, topic_title, post_id, e)

    with db.session() as s:
        pub = s.get(Publication, pub_id)
        pub.state, pub.sent_at, pub.thread_id = PubState.SENT, now(), thread
        pub.message_ids, pub.with_media, pub.error = ids, bool(files), ""
        pub.post.status = PostStatus.PUBLISHED
        search.index(s, pub.post)
        audit.record(s, 0, "post.sent", post_id, topic=topic_title)
    return Sent(True, post_id=post_id)


def _photos(post: Post) -> list[str]:
    if post.source and not post.source.take_photos:
        return []
    return [m["url"] for m in post.media or [] if m.get("kind") == "photo" and m.get("url")][:MAX_PHOTOS]


async def _send(bot: Bot, chat: int, thread: int, html: str, files: list) -> list[int]:
    if not files:
        msg = await bot.send_message(
            chat, html, message_thread_id=thread, parse_mode="HTML", link_preview_options=NO_PREVIEW
        )
        return [msg.message_id]
    if len(files) == 1:
        msg = await bot.send_photo(chat, files[0], message_thread_id=thread, caption=html, parse_mode="HTML")
        return [msg.message_id]
    album = [
        InputMediaPhoto(media=f, caption=html if i == 0 else None, parse_mode="HTML")
        for i, f in enumerate(files)
    ]
    return [m.message_id for m in await bot.send_media_group(chat, album, message_thread_id=thread)]


def _update(db: Database, pub_id: int, **values) -> None:
    with db.session() as s:
        pub = s.get(Publication, pub_id)
        for k, v in values.items():
            setattr(pub, k, v)


def _back_to_review(pub: Publication, why: str) -> None:
    pub.state, pub.error = PubState.CANCELLED, why
    pub.post.status, pub.post.stage = PostStatus.REVIEW, why


def _failed(
    db: Database, pub_id: int, topic_id: int, topic_title: str, post_id: int, e: TelegramAPIError
) -> Sent:
    from vestnik.db.models import Topic

    if isinstance(e, TelegramNetworkError) and "connector" in str(e).lower():
        # соединение не установилось: запрос точно не ушёл
        _update(db, pub_id, state=PubState.QUEUED, not_before=now() + timedelta(minutes=1))
        return Sent(False, post_id=post_id)
    if _no_rights(e):
        with db.session() as s:
            settings.put(s, "stopped", True)
        _update(db, pub_id, state=PubState.QUEUED)
        return Sent(
            False,
            f"Бот не может писать в группу: {e}. Публикации остановлены. Верните боту права админа и снимите стоп-кран.",
            post_id,
        )
    if _topic_gone(e):
        with db.session() as s:
            topic = s.get(Topic, topic_id)
            topic.thread_id, topic.broken = None, "тема удалена или закрыта в группе"
            _back_to_review(s.get(Publication, pub_id), f"тема «{topic_title}» удалена или закрыта")
        return Sent(
            False,
            f"Тема «{topic_title}» удалена или закрыта. Пост №{post_id} вернулся на модерацию. Создайте тему заново: /setup или /bind.",
            post_id,
        )
    if isinstance(e, TelegramBadRequest):
        with db.session() as s:
            _back_to_review(s.get(Publication, pub_id), f"Telegram не принял пост: {e}")
        return Sent(False, f"Пост №{post_id} Telegram не принял: {e}. Он вернулся на модерацию.", post_id)
    # обрыв связи или ошибка сервера: пост мог уйти, поэтому не повторяем
    _update(db, pub_id, state=PubState.UNCERTAIN, error=f"неизвестно, вышел ли пост: {type(e).__name__}")
    return Sent(
        False,
        f"Неясно, вышел ли пост №{post_id}: связь оборвалась при отправке. Проверьте тему «{topic_title}» и нажмите кнопку в очереди.",
        post_id,
    )


async def refresh_mark(bot: Bot, db: Database, post_id: int, fallback_group: int) -> bool:
    """Повтор на другой площадке: дописывает второй источник в пометку вышедшего поста."""
    with db.session() as s:
        pub = s.query(Publication).filter_by(post_id=post_id, state=PubState.SENT).one_or_none()
        if pub is None or not pub.message_ids or len(marks := marks_for(s, pub.post)) != 2:
            return False
        chat, message_id, with_media = group_id(s, fallback_group), pub.message_ids[0], pub.with_media
        html = render(pub.post.title, pub.post.body, marks, with_media)
    try:
        if with_media:
            await bot.edit_message_caption(
                chat_id=chat, message_id=message_id, caption=html, parse_mode="HTML"
            )
        else:
            await bot.edit_message_text(
                html, chat_id=chat, message_id=message_id, parse_mode="HTML", link_preview_options=NO_PREVIEW
            )
    except TelegramAPIError as e:
        log.info("пометка поста %s не обновлена: %s", post_id, e)
        return False
    return True


async def unpublish(bot: Bot, db: Database, post_id: int, fallback_group: int) -> bool:
    """Удаляет вышедший пост из группы. True — в группе его больше нет."""
    with db.session() as s:
        pub = s.query(Publication).filter_by(post_id=post_id).one_or_none()
        if pub is None or not pub.message_ids:
            return True
        chat, ids = group_id(s, fallback_group), list(pub.message_ids)
    try:
        await bot.delete_messages(chat, ids)
    except TelegramAPIError as e:
        log.warning("пост %s не удалён: %s", post_id, e)
        return False
    return True
