"""Группа: новички, спам, флуд, чужая тема, жалобы."""

import asyncio
import logging
import time
from collections import deque
from datetime import timedelta

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import IS_MEMBER, IS_NOT_MEMBER, ChatMemberUpdatedFilter, Command
from aiogram.types import CallbackQuery, ChatMemberUpdated, InlineKeyboardMarkup, Message
from sqlalchemy import func, select, update

from vestnik.bot.context import App
from vestnik.bot.moderation.punish import FREE, MUTED, is_untouchable, punish
from vestnik.bot.ui import Act, Ctx, Page, btn, e, screen
from vestnik.db.models import ActionLog, ChatMember, Report, Topic, now
from vestnik.services import audit, chatguard, settings

log = logging.getLogger(__name__)
router = Router(name="guard")
router.message.filter(F.chat.type == "supergroup")
router.chat_member.filter(F.chat.type == "supergroup")
flood = chatguard.Flood()
_joins: deque[float] = deque(maxlen=200)
_raid_until = 0.0
_hints: dict[int, float] = {}


def our_group(app: App, chat_id: int) -> bool:
    with app.db.session() as s:
        return chat_id == (settings.get(s, "group_id") or app.env.group_id)


async def delete_later(app: App, chat_id: int, message_id: int, seconds: float) -> None:
    await asyncio.sleep(seconds)
    try:
        await app.bot.delete_message(chat_id, message_id)
    except TelegramAPIError:
        log.debug("сообщение уже удалено")


# --- вход и выход ---


@router.chat_member(ChatMemberUpdatedFilter(IS_NOT_MEMBER >> IS_MEMBER))
async def joined(event: ChatMemberUpdated, app: App) -> None:
    global _raid_until
    if not our_group(app, event.chat.id) or event.new_chat_member.user.is_bot:
        return
    user = event.new_chat_member.user
    with app.db.session() as s:
        row = s.get(ChatMember, user.id)
        if row is None:
            s.add(ChatMember(user_id=user.id))
        else:
            row.joined_at, row.left_at = now(), None
        verified = bool(row and row.verified)
        guard = settings.get(s, "chat_guard")
        limit, window = settings.get(s, "raid_joins"), settings.get(s, "raid_seconds")
        welcome, minutes = settings.get(s, "welcome_text"), settings.get(s, "captcha_minutes")
        talk = s.scalar(select(Topic.thread_id).where(Topic.key == "talk"))
    if not guard or verified:
        return
    moment = time.monotonic()
    _joins.append(moment)
    if sum(moment - t <= window for t in _joins) >= limit:
        if moment > _raid_until:
            await app.alert(
                f"Массовый заход: больше {limit} новичков за {window} сек. Они не смогут писать, пока вы не разберётесь.",
                "chat.moderate",
            )
        _raid_until = moment + 600
    try:
        await app.bot.restrict_chat_member(event.chat.id, user.id, MUTED)
    except TelegramAPIError as err:
        log.warning("новичок не ограничен: %s", err)
        return
    if moment < _raid_until:
        return  # во время налёта не приветствуем
    markup = InlineKeyboardMarkup(inline_keyboard=[[btn("Я не робот, пустите", "human", user.id)]])
    msg = await app.bot.send_message(
        event.chat.id,
        f"{e(user.full_name)}, {e(welcome[:1].lower() + welcome[1:])}",
        message_thread_id=talk,
        reply_markup=markup,
        parse_mode="HTML",
    )
    app.spawn(_wait_human(app, event.chat.id, user.id, msg.message_id, minutes * 60))


async def _wait_human(app: App, chat_id: int, user_id: int, message_id: int, seconds: float) -> None:
    await delete_later(app, chat_id, message_id, seconds)
    with app.db.session() as s:
        row = s.get(ChatMember, user_id)
        if row is None or row.verified or row.left_at:
            return
    try:  # не ответил — выходит без бана и может зайти снова
        await app.bot.unban_chat_member(chat_id, user_id)
    except TelegramAPIError as err:
        log.warning("новичок не удалён: %s", err)


@router.callback_query(Act.filter(F.act == "human"), F.message.chat.type == "supergroup")
async def human(q: CallbackQuery, callback_data: Act, app: App) -> None:
    if q.from_user.id != callback_data.id:
        await q.answer("Эта кнопка не для вас.")
        return
    with app.db.session() as s:
        row = s.get(ChatMember, q.from_user.id)
        if row is None:
            row = ChatMember(user_id=q.from_user.id)
            s.add(row)
        row.verified = True
    await app.bot.restrict_chat_member(q.message.chat.id, q.from_user.id, FREE)
    await q.answer("Добро пожаловать!")
    await delete_later(app, q.message.chat.id, q.message.message_id, 0)


@router.chat_member(ChatMemberUpdatedFilter(IS_MEMBER >> IS_NOT_MEMBER))
async def left(event: ChatMemberUpdated, app: App) -> None:
    if our_group(app, event.chat.id):
        with app.db.session() as s:
            s.execute(
                update(ChatMember)
                .where(ChatMember.user_id == event.new_chat_member.user.id)
                .values(left_at=now())
            )


# --- жалобы ---


@router.message(Command("report"))
async def report(message: Message, app: App) -> None:
    if not our_group(app, message.chat.id) or not message.from_user:
        return
    target = message.reply_to_message
    # в теме любое сообщение формально отвечает на создание темы
    if target is None or target.forum_topic_created or target.from_user is None:
        note = await message.reply("Ответьте командой /report на сообщение, на которое жалуетесь.")
        app.spawn(delete_later(app, message.chat.id, note.message_id, 30))
        return
    if target.from_user.id in (app.bot.id, message.from_user.id):
        return
    with app.db.session() as s:
        exists = s.scalar(
            select(Report.id).where(
                Report.message_id == target.message_id, Report.reporter_id == message.from_user.id
            )
        )
        if exists:
            return
        row = Report(
            message_id=target.message_id,
            thread_id=message.message_thread_id,
            offender_id=target.from_user.id,
            reporter_id=message.from_user.id,
            excerpt=(target.text or target.caption or "[без текста]")[:500],
        )
        s.add(row)
        s.flush()
        same = s.scalar(select(func.count(Report.id)).where(Report.message_id == target.message_id))
        page = _report_card(app, s, row)
    if same == 1:  # остальные жалобы на то же сообщение попадут в ту же карточку
        await app.tell_staff("chat.moderate", page.text, page.markup)
    note = await message.reply("Спасибо, модератор посмотрит.")
    app.spawn(delete_later(app, message.chat.id, note.message_id, 20))
    app.spawn(delete_later(app, message.chat.id, message.message_id, 20))


def _report_card(app: App, s, r: Report) -> Page:
    group = settings.get(s, "group_id") or app.env.group_id
    count = s.scalar(select(func.count(Report.id)).where(Report.message_id == r.message_id))
    url = f"https://t.me/c/{str(group).removeprefix('-100')}/{r.message_id}"
    text = (
        f"🚨 <b>Жалоба №{r.id}</b>"
        + (f" · пожаловались: {count}" if count > 1 else "")
        + f"\nНа: <code>{r.offender_id}</code> · предупреждений: {chatguard.active_warnings(s, r.offender_id)}\n\n"
        f"{e(r.excerpt)}\n\n<a href='{url}'>Открыть сообщение</a>"
    )
    rows = [
        [btn("🗑 Удалить", "repdo", r.id, "del"), btn("⚠️ Удалить и предупредить", "repdo", r.id, "warn")],
        [btn("👌 Всё в порядке", "repdo", r.id, "ok")],
        [btn("‹ К жалобам", "reps")],
    ]
    return Page(text, rows)


@screen("reps", "chat.moderate")
async def reports(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        items = list(
            s.scalars(
                select(Report)
                .where(Report.status == "new")
                .group_by(Report.message_id)
                .order_by(Report.id)
                .limit(10)
            )
        )
        if ctx.id and (one := s.get(Report, ctx.id)):
            return _report_card(ctx.app, s, one)
        rows = [[btn(f"№{r.id} {r.excerpt[:40]}", "reps", r.id)] for r in items]
    return Page(
        "<b>Жалобы</b>\n" + ("Выберите жалобу." if rows else "Новых нет."), [*rows, [btn("‹ В пульт", "adm")]]
    )


@screen("repdo", "chat.moderate")
async def decide_report(ctx: Ctx) -> Page | str:
    app = ctx.app
    with app.db.session() as s:
        r = s.get(Report, ctx.id)
        if r is None:
            return "Жалобы уже нет."
        # все жалобы на одно сообщение решаются вместе и только один раз
        done = s.execute(
            update(Report)
            .where(Report.message_id == r.message_id, Report.status == "new")
            .values(status="done", decided_by=ctx.user_id)
        )
        if done.rowcount == 0:
            return "Уже обработано."
        group = settings.get(s, "group_id") or app.env.group_id
        message_id, offender, excerpt = r.message_id, r.offender_id, r.excerpt
    toast = "Оставили"
    if ctx.arg in ("del", "warn"):
        await remove(app, group, message_id, offender, "жалоба", ctx.user_id)
        toast = "Удалено"
    if ctx.arg == "warn":
        step = await punish(app, group, offender, f"жалоба: {excerpt[:80]}", ctx.user_id)
        toast = f"Удалено, {step}" if step else "Удалено. Это админ, наказание не применяется"
    ctx.id = 0
    page = await reports(ctx)
    page.toast = toast
    return page


async def remove(app: App, chat_id: int, message_id: int, user_id: int, reason: str, by: int = 0) -> bool:
    try:
        await app.bot.delete_message(chat_id, message_id)
    except TelegramAPIError as err:
        log.info("сообщение не удалено: %s", err)
        return False
    with app.db.session() as s:
        audit.record(s, by, "chat.delete", user_id, reason=reason, message=message_id)
    return True


# --- каждое сообщение ---


@router.message(F.from_user, ~F.from_user.is_bot)
async def watch(message: Message, app: App) -> None:
    user, chat = message.from_user, message.chat
    with app.db.session() as s:
        if not settings.get(s, "chat_guard") or chat.id != (settings.get(s, "group_id") or app.env.group_id):
            return
        newcomer = chatguard.is_newcomer(s, user.id)
        flood_n, flood_s = settings.get(s, "flood_messages"), settings.get(s, "flood_seconds")
        cut, doubt = settings.get(s, "spam_delete_score"), settings.get(s, "spam_review_score")
        here = (
            s.scalar(select(Topic.key).where(Topic.thread_id == message.message_thread_id))
            if message.message_thread_id
            else ""
        )
    if message.sender_chat or await is_untouchable(app, chat.id, user.id):
        return

    # альбом приходит пачкой сообщений, считаем его за одно
    first_of_album = not message.media_group_id or not _seen_album(message.media_group_id)
    if first_of_album and flood.hit(user.id, flood_n, flood_s):
        await remove(app, chat.id, message.message_id, user.id, "флуд")
        await _announce(
            app, message, await punish(app, chat.id, user.id, "флуд"), "слишком много сообщений подряд"
        )
        return

    text = message.text or message.caption or ""
    entities = message.entities or message.caption_entities or []
    links = sum(x.type in ("url", "text_link") for x in entities)
    mentions = sum(x.type in ("mention", "text_mention") for x in entities)
    forwarded = message.forward_origin is not None

    verdict = chatguard.spam_score(text, links, forwarded, newcomer, mentions)
    if verdict.score >= cut:
        await remove(app, chat.id, message.message_id, user.id, "спам")
        await _announce(
            app,
            message,
            await punish(app, chat.id, user.id, "спам: " + "; ".join(verdict.reasons)[:150]),
            "похоже на рекламу или спам",
        )
        return
    if newcomer and (links or forwarded):
        await remove(app, chat.id, message.message_id, user.id, "ссылка от новичка")
        await _say(app, message, "в первые сутки ссылки и пересылки недоступны. Напишите своими словами.")
        return
    if verdict.score >= doubt:
        await _ask_moderator(app, message, text, verdict.reasons)
        return
    if (
        here
        and (key := chatguard.better_topic(text, here))
        and time.monotonic() - _hints.get(user.id, -1e9) > 600
    ):
        _hints[user.id] = time.monotonic()
        with app.db.session() as s:
            t = s.scalar(select(Topic).where(Topic.key == key))
            target = (t.title, t.thread_id) if t and t.thread_id else None
        if target:
            url = f"https://t.me/c/{str(chat.id).removeprefix('-100')}/{target[1]}"
            await _say(
                app,
                message,
                f'для такого есть тема <a href="{url}">{e(target[0])}</a>, там вас быстрее увидят.',
                120,
            )


_albums: deque[str] = deque(maxlen=100)


def _seen_album(group: str) -> bool:
    if group in _albums:
        return True
    _albums.append(group)
    return False


async def _say(app: App, message: Message, html: str, seconds: float = 60) -> None:
    try:
        note = await app.bot.send_message(
            message.chat.id,
            f"{e(message.from_user.full_name)}, {html}",
            message_thread_id=message.message_thread_id,
            parse_mode="HTML",
        )
    except TelegramAPIError as err:
        log.info("подсказка не отправлена: %s", err)
        return
    app.spawn(delete_later(app, message.chat.id, note.message_id, seconds))


async def _announce(app: App, message: Message, step: str, why: str) -> None:
    if not step:
        return
    await _say(app, message, f"{why}. Мера: {step}.")
    with app.db.session() as s:
        row = s.scalar(
            select(ActionLog)
            .where(
                ActionLog.target == str(message.from_user.id),
                ActionLog.action.like("chat.%"),
                ActionLog.action != "chat.delete",
            )
            .order_by(ActionLog.id.desc())
            .limit(1)
        )
        action_id = row.id if row else 0
    text = f"🛡 {e(message.from_user.full_name)}: {why}. Мера: {step}.\n\n{e((message.text or message.caption or '')[:300])}"
    await app.tell_staff(
        "chat.moderate", text, InlineKeyboardMarkup(inline_keyboard=[[btn("↩️ Отменить", "undo", action_id)]])
    )


async def _ask_moderator(app: App, message: Message, text: str, reasons: list[str]) -> None:
    """Сомневаемся — решает человек: оформляем как жалобу от бота."""
    with app.db.session() as s:
        recent = s.scalar(
            select(func.count(Report.id)).where(
                Report.offender_id == message.from_user.id,
                Report.reporter_id == 0,
                Report.at >= now() - timedelta(minutes=10),
            )
        )
        if recent:
            return
        row = Report(
            message_id=message.message_id,
            thread_id=message.message_thread_id,
            offender_id=message.from_user.id,
            reporter_id=0,
            excerpt=text[:500],
        )
        s.add(row)
        s.flush()
        page = _report_card(app, s, row)
    await app.tell_staff(
        "chat.moderate", page.text + f"\n<i>Бот сомневается: {e('; '.join(reasons))[:300]}</i>", page.markup
    )
