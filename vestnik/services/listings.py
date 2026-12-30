"""Объявления и новости жителей. Всё, что прислали люди, проходит через модератора."""

import logging
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from vestnik.collectors.base import Media, RawPost
from vestnik.db.models import Listing, Post, PostStatus, Publication, PubState, now
from vestnik.pipeline.engine import process
from vestnik.publisher.render import compose, render
from vestnik.services import queue, settings
from vestnik.services.intake import build_context
from vestnik.services.topics import by_key

log = logging.getLogger(__name__)

KINDS = {  # ключ: (кнопка, тема, слово закрытия)
    "sell": ("🛒 Продам", "market", "Продано"),
    "buy": ("🔍 Куплю", "market", "Куплено"),
    "give": ("🎁 Отдам даром", "market", "Отдано"),
    "home": ("🏠 Жильё, участок", "housing", "Неактуально"),
    "job": ("💼 Работа", "jobs", "Неактуально"),
    "ride": ("🚗 Попутчики", "rides", "Неактуально"),
    "lost": ("🔎 Потерял", "lostfound", "Нашлось"),
    "found": ("🔎 Нашёл", "lostfound", "Хозяин найден"),
}
BUMP_EVERY = timedelta(days=3)
MAX_ACTIVE = 10


class Refused(Exception):
    """Такой текст публиковать нельзя; причину показываем автору."""


def _post(s: Session, user_id: int, text: str, photos: list[str], topic_key: str) -> Post:
    raw = RawPost(
        "bot", "bot", uuid.uuid4().hex, "", now(), text, media=[Media("photo", f"tg:{p}") for p in photos]
    )
    ctx = build_context(s, None)
    ctx.known = []
    d = process(raw, ctx)
    if d.status == "forbidden":
        raise Refused("Такой текст не публикуем: он затрагивает частных людей, детей или нарушает правила.")
    if len(text.split()) < 3:
        raise Refused("Слишком коротко. Напишите хотя бы одно предложение.")
    # остальное решает модератор: здесь только подсказка, почему спорно
    post = Post(
        author_id=user_id,
        platform="bot",
        ext_id=raw.ext_id,
        published_at=raw.published_at,
        raw_text=text,
        media=[{"kind": "photo", "url": m.url, "title": ""} for m in raw.media],
        status=PostStatus.REVIEW,
        stage="от жителя",
        reasons=[] if d.status == "ok" else d.reasons,
        ad_score=d.ad_score,
        text_hash=d.text_hash,
        norm_text=d.norm_text,
        topic=by_key(s, topic_key or d.topic or "news") or by_key(s, "news"),
        confidence=100 if topic_key else d.confidence,
    )
    post.title, post.body = compose(text, full=True)
    s.add(post)
    s.flush()
    return post


def submit_news(s: Session, user_id: int, text: str, photos: list[str]) -> Post:
    """Новость анонимна для группы: автор виден только модератору."""
    return _post(s, user_id, text, photos, "")


def listing_text(text: str, price: str, place: str, contact: str) -> str:
    extra = [
        f"{name}: {value}"
        for name, value in (("Цена", price), ("Место", place), ("Контакт", contact))
        if value
    ]
    return text.strip() + ("\n" + "\n".join(extra) if extra else "")


def submit(
    s: Session, user_id: int, kind: str, text: str, photos: list[str], price: str, place: str, contact: str
) -> Listing:
    active = s.scalars(
        select(Listing).where(Listing.user_id == user_id, Listing.status.in_(("review", "active")))
    ).all()
    if len(active) >= MAX_ACTIVE:
        raise Refused(f"У вас уже {MAX_ACTIVE} объявлений. Закройте ненужные в разделе «Мои объявления».")
    post = _post(s, user_id, listing_text(text, price, place, contact), photos, KINDS[kind][1])
    row = Listing(
        user_id=user_id,
        post_id=post.id,
        kind=kind,
        text=text,
        photos=photos,
        price=price,
        place=place,
        contact=contact,
    )
    s.add(row)
    s.flush()
    return row


def mine(s: Session, user_id: int) -> list[Listing]:
    q = (
        select(Listing)
        .where(Listing.user_id == user_id, Listing.status.in_(("review", "active", "expired")))
        .order_by(Listing.id.desc())
    )
    return list(s.scalars(q.limit(20)))


def on_decision(s: Session, post_id: int, status: str) -> tuple[int, str] | None:
    """Модератор решил: возвращает (кому, что) сообщить."""
    post = s.get(Post, post_id)
    if post is None or post.author_id is None:
        return None
    row = s.scalar(select(Listing).where(Listing.post_id == post_id))
    if row:
        row.status = status
        if status == "active":
            row.expires_at = now() + timedelta(days=settings.get(s, "listing_days"))
    what = "Ваше объявление" if row else "Ваша новость"
    done = "одобрено и скоро выйдет" if row else "одобрена и скоро выйдет"
    no = "не прошло проверку" if row else "не прошла проверку"
    return (
        post.author_id,
        f"✅ {what} {done}."
        if status == "active"
        else f"✖️ {what} {no}. Можно изменить текст и прислать ещё раз.",
    )


def prolong(s: Session, listing_id: int, user_id: int) -> bool:
    row = _own(s, listing_id, user_id)
    if row is None or row.status not in ("active", "expired"):
        return False
    row.status, row.reminded = "active", False
    row.expires_at = now() + timedelta(days=settings.get(s, "listing_days"))
    return True


def _own(s: Session, listing_id: int, user_id: int) -> Listing | None:
    row = s.get(Listing, listing_id)
    return row if row and row.user_id == user_id else None


def can_bump(row: Listing) -> bool:
    last = row.bumped_at or row.created_at
    return row.status == "active" and now() - last >= BUMP_EVERY


async def bump(app, listing_id: int, user_id: int) -> str:
    """Поднять: старое сообщение удаляем и ставим объявление в очередь заново."""
    from vestnik.publisher.sender import unpublish

    with app.db.session() as s:
        row = _own(s, listing_id, user_id)
        if row is None or row.status != "active":
            return "Поднять можно только действующее объявление."
        if not can_bump(row):
            return "Поднимать можно раз в 3 дня."
        pub = s.scalar(select(Publication).where(Publication.post_id == row.post_id))
        if pub is None or pub.state != PubState.SENT:
            return "Объявление ещё не вышло."
        post_id = row.post_id
    if not await unpublish(app.bot, app.db, post_id, app.env.group_id):
        return "Telegram не дал убрать старое сообщение. Попробуйте позже."
    with app.db.session() as s:
        row, pub = (
            s.get(Listing, listing_id),
            s.scalar(select(Publication).where(Publication.post_id == post_id)),
        )
        row.bumped_at = now()
        pub.state, pub.message_ids = PubState.CANCELLED, []
        queue.enqueue(s, pub.post)
    app.wake.set()
    return "Готово: объявление выйдет заново."


async def close(app, listing_id: int, user_id: int | None, word: str = "", status: str = "closed") -> bool:
    """Закрывает объявление и помечает сообщение в группе."""
    from aiogram.exceptions import TelegramAPIError

    from vestnik.publisher.sender import NO_PREVIEW, group_id

    with app.db.session() as s:
        row = s.get(Listing, listing_id) if user_id is None else _own(s, listing_id, user_id)
        if row is None or row.status not in ("review", "active", "expired"):
            return False
        row.status = status
        word = word or KINDS[row.kind][2]
        post = s.get(Post, row.post_id) if row.post_id else None
        pub = s.scalar(select(Publication).where(Publication.post_id == row.post_id))
        if post and post.status in (PostStatus.REVIEW, PostStatus.PREVIEW):
            post.status, post.stage = PostStatus.REMOVED, "закрыто автором"
        if pub and pub.state == PubState.QUEUED:
            queue.cancel(s, pub.id)
            post.status = PostStatus.REMOVED
        if pub is None or pub.state != PubState.SENT or not pub.message_ids:
            return True
        chat, message_id, with_media = group_id(s, app.env.group_id), pub.message_ids[0], pub.with_media
        html = render(f"✅ {word}. {post.title}", post.body, [], with_media)
    try:
        if with_media:
            await app.bot.edit_message_caption(
                chat_id=chat, message_id=message_id, caption=html, parse_mode="HTML"
            )
        else:
            await app.bot.edit_message_text(
                html, chat_id=chat, message_id=message_id, parse_mode="HTML", link_preview_options=NO_PREVIEW
            )
    except TelegramAPIError as e:
        log.info("объявление %s не помечено в группе: %s", listing_id, e)
    return True


async def expire(app) -> None:
    """За сутки до конца срока напоминаем, в срок — закрываем."""
    from vestnik.bot.ui import InlineKeyboardMarkup, btn, e

    with app.db.session() as s:
        active = select(Listing).where(Listing.status == "active", Listing.expires_at.is_not(None))
        soon = [
            (x.id, x.user_id, x.text[:60])
            for x in s.scalars(
                active.where(Listing.reminded.is_(False), Listing.expires_at <= now() + timedelta(days=1))
            )
        ]
        over = [(x.id, x.user_id, x.text[:60]) for x in s.scalars(active.where(Listing.expires_at <= now()))]
        for i, _, _ in soon:
            s.get(Listing, i).reminded = True
    ended = {i for i, _, _ in over}
    for i, uid, text in soon:
        if i not in ended:
            markup = InlineKeyboardMarkup(
                inline_keyboard=[[btn("🔄 Продлить", "lpro", i), btn("✅ Закрыть", "lclose", i)]]
            )
            await app.tell(uid, f"Завтра закончится срок объявления «{e(text)}».", markup)
    for i, uid, text in over:
        await close(app, i, None, "Срок истёк", "expired")
        markup = InlineKeyboardMarkup(inline_keyboard=[[btn("🔄 Продлить", "lpro", i)]])
        await app.tell(uid, f"Срок объявления «{e(text)}» закончился.", markup)
