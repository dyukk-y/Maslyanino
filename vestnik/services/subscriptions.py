"""Подписки на темы и слова, тихие часы, дайджест."""

import asyncio
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from vestnik.config import TZ
from vestnik.db.models import Notice, Post, PostStatus, Publication, PubState, Subscription, Topic, User, now
from vestnik.pipeline.text import lemmas
from vestnik.services import settings

MAX_SUBS = 30
DIGEST_HOURS = {"morning": 8, "evening": 19}


def toggle_topic(s: Session, user_id: int, topic_key: str) -> bool:
    """True — подписали, False — отписали."""
    row = s.scalar(
        select(Subscription).where(
            Subscription.user_id == user_id, Subscription.kind == "topic", Subscription.value == topic_key
        )
    )
    if row:
        s.delete(row)
        return False
    s.add(Subscription(user_id=user_id, kind="topic", value=topic_key))
    return True


def add_words(s: Session, user_id: int, text: str) -> list[str]:
    have = {x.value for x in of(s, user_id)}
    added = []
    for part in text.split(","):
        value = " ".join(lemmas(part))[:64]
        if len(value) >= 3 and value not in have and len(have) < MAX_SUBS:
            s.add(Subscription(user_id=user_id, kind="word", value=value))
            have.add(value)
            added.append(value)
    return added


def of(s: Session, user_id: int) -> list[Subscription]:
    return list(
        s.scalars(select(Subscription).where(Subscription.user_id == user_id).order_by(Subscription.id))
    )


def matches(subs: list[Subscription], topic_key: str, post_lemmas: set[str]) -> bool:
    return any(
        x.value == topic_key if x.kind == "topic" else set(x.value.split()) <= post_lemmas for x in subs
    )


def quiet_until(user: User, moment: datetime) -> datetime:
    """Когда можно писать человеку: сейчас или в конце его тихих часов."""
    from vestnik.services.queue import is_night

    if not is_night(moment, user.quiet_from, user.quiet_to):
        return moment
    local = moment.astimezone(TZ)
    end = local.replace(hour=user.quiet_to, minute=0, second=0, microsecond=0)
    return end if end > local else end + timedelta(days=1)


def on_published(s: Session, post_id: int) -> int:
    post = s.get(Post, post_id)
    if post is None or post.topic is None:
        return 0
    present = set(lemmas(f"{post.title} {post.body}"))
    by_user: dict[int, list[Subscription]] = {}
    for sub in s.scalars(select(Subscription)):
        by_user.setdefault(sub.user_id, []).append(sub)
    count = 0
    for uid, subs in by_user.items():
        user = s.get(User, uid)
        if user is None or user.blocked or user.digest != "off" or uid == post.author_id:
            continue
        if matches(subs, post.topic.key, present) and not s.scalar(
            select(Notice.id).where(Notice.user_id == uid, Notice.post_id == post_id)
        ):
            s.add(Notice(user_id=uid, post_id=post_id, not_before=quiet_until(user, now())))
            count += 1
    return count


def post_link(pub: Publication | None, post: Post, group: int) -> str:
    """Ссылка на сообщение в группе, а если поста там нет — на оригинал."""
    if pub and pub.state == PubState.SENT and pub.message_ids and group:
        return f"https://t.me/c/{str(group).removeprefix('-100')}/{pub.thread_id}/{pub.message_ids[0]}"
    return post.url


async def deliver(app, limit: int = 100) -> None:
    from vestnik.bot.ui import e

    with app.db.session() as s:
        group = settings.get(s, "group_id") or app.env.group_id
        rows = list(
            s.scalars(
                select(Notice)
                .where(Notice.sent_at.is_(None), Notice.not_before <= now())
                .order_by(Notice.id)
                .limit(limit)
            )
        )
        todo = []
        for n in rows:
            n.sent_at = now()  # отмечаем заранее: лучше пропустить уведомление, чем прислать дважды
            post = s.get(Post, n.post_id)
            pub = s.scalar(select(Publication).where(Publication.post_id == n.post_id))
            if post and post.status == PostStatus.PUBLISHED:
                todo.append((n.user_id, f'🔔 <a href="{e(post_link(pub, post, group))}">{e(post.title)}</a>'))
    for uid, text in todo:
        await app.tell(uid, text)
        await asyncio.sleep(0.05)


def digest_text(s: Session, user: User, group: int) -> str:
    from vestnik.bot.ui import e

    subs = of(s, user.id)
    rows = s.execute(
        select(Post, Publication)
        .join(Publication, Publication.post_id == Post.id)
        .where(Post.status == PostStatus.PUBLISHED, Publication.sent_at >= now() - timedelta(days=1))
        .order_by(Post.topic_id, Publication.sent_at)
    ).all()
    lines, last_topic = [], None
    for post, pub in rows:
        if subs and not matches(
            subs, post.topic.key if post.topic else "", set(lemmas(f"{post.title} {post.body}"))
        ):
            continue
        if post.topic_id != last_topic:
            last_topic = post.topic_id
            topic = s.get(Topic, post.topic_id)
            lines.append(f"\n<b>{e(topic.title) if topic else 'Прочее'}</b>")
        lines.append(f'• <a href="{e(post_link(pub, post, group))}">{e(post.title)}</a>')
        if len(lines) >= 40:
            break
    return "<b>Дайджест за сутки</b>\n" + "\n".join(lines) if lines else ""


async def digests(app, moment: datetime | None = None) -> None:
    local = (moment or now()).astimezone(TZ)
    today = f"{local:%Y-%m-%d}"
    kinds = [k for k, h in DIGEST_HOURS.items() if h <= local.hour < h + 3]  # бот мог проспать нужный час
    if not kinds:
        return
    todo = []
    with app.db.session() as s:
        group = settings.get(s, "group_id") or app.env.group_id
        for user in s.scalars(
            select(User).where(User.digest.in_(kinds), User.digest_sent_on != today, User.blocked.is_(False))
        ):
            user.digest_sent_on = today
            if text := digest_text(s, user, group):
                todo.append((user.id, text))
    for uid, text in todo:
        await app.tell(uid, text)
        await asyncio.sleep(0.05)
