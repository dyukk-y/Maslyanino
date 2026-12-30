"""Темы: панель и команды группы /setup, /bind, /id."""

import asyncio
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    ChatMemberAdministrator,
    ChatMemberOwner,
    InlineKeyboardMarkup,
    Message,
)
from sqlalchemy import select

from vestnik.bot.context import App
from vestnik.bot.ui import Act, Ctx, Page, btn, e, grid, reply, screen
from vestnik.db.models import Topic
from vestnik.services import audit, settings, topics

log = logging.getLogger(__name__)
router = Router(name="group-setup")
router.message.filter(F.chat.type == "supergroup")
KINDS = {
    "auto": "сама определяет вид",
    "mixed": "сборная (с пометкой)",
    "single": "одного сообщества (без пометки)",
}
NEEDED = {
    "can_manage_topics": "управление темами",
    "can_delete_messages": "удаление сообщений",
    "can_restrict_members": "блокировка участников",
    "can_pin_messages": "закрепление сообщений",
}


async def missing_rights(bot: Bot, chat_id: int) -> list[str]:
    me = await bot.get_chat_member(chat_id, bot.id)
    if isinstance(me, ChatMemberOwner):
        return []
    if not isinstance(me, ChatMemberAdministrator):
        return ["права администратора"]
    return [title for name, title in NEEDED.items() if not getattr(me, name, False)]


@router.message(Command("id"))
async def group_id(message: Message) -> None:
    thread = f"\nТема: <code>{message.message_thread_id}</code>" if message.message_thread_id else ""
    await message.reply(f"Группа: <code>{message.chat.id}</code>{thread}", parse_mode="HTML")


@router.message(Command("setup"))
async def setup(message: Message, app: App) -> None:
    if not message.from_user or not app.can(message.from_user.id, "topics"):
        return
    chat = await app.bot.get_chat(message.chat.id)
    if not chat.is_forum:
        await message.reply(
            "В группе выключены темы. Откройте: Настройки группы → Темы → Включить. Потом повторите /setup."
        )
        return
    lacking = await missing_rights(app.bot, message.chat.id)
    if "управление темами" in lacking or "права администратора" in lacking:
        await message.reply(
            "Не хватает прав: " + ", ".join(lacking) + ". Назначьте бота администратором и повторите /setup."
        )
        return
    with app.db.session() as s:
        current = settings.get(s, "group_id") or app.env.group_id
        if current and current != message.chat.id and message.from_user.id != app.owner:
            return
        settings.put(s, "group_id", message.chat.id)
        topics.ensure_defaults(s)
        todo = [
            (t.id, t.title, t.closed)
            for t in s.scalars(select(Topic).where(Topic.thread_id.is_(None)).order_by(Topic.position))
        ]
    made = 0
    for topic_id, title, closed in todo:
        try:
            thread = await _create(app.bot, message.chat.id, title)
        except TelegramAPIError as err:
            await message.reply(f"Тему «{title}» создать не удалось: {err}")
            break
        with app.db.session() as s:  # ID сохраняем сразу: повторный /setup не создаст вторую
            t = s.get(Topic, topic_id)
            t.thread_id, t.broken = thread, ""
            audit.record(s, message.from_user.id, "topic.edit", title)
        made += 1
        if closed:
            await _fill_navigation(app, message.chat.id, topic_id, thread)
        await asyncio.sleep(0.3)
    text = f"Готово. Создано тем: {made}." if made else "Все темы уже созданы."
    if lacking:
        text += "\nЕщё не хватает прав: " + ", ".join(lacking) + "."
    await message.reply(text + "\nДальше — в личке бота: /admin")


async def _create(bot: Bot, chat_id: int, title: str) -> int:
    for _ in range(3):
        try:
            return (await bot.create_forum_topic(chat_id, title[:128])).message_thread_id
        except TelegramRetryAfter as err:
            await asyncio.sleep(err.retry_after + 1)
    return (await bot.create_forum_topic(chat_id, title[:128])).message_thread_id


async def ensure_thread(app: App, topic_id: int) -> str:
    """Создаёт тему в группе, если её ещё нет. Возвращает текст ошибки или пустую строку."""
    with app.db.session() as s:
        t = s.get(Topic, topic_id)
        group, title, exists = settings.get(s, "group_id") or app.env.group_id, t.title, bool(t.thread_id)
    if exists:
        return ""
    if not group:
        return "группа ещё не привязана: отправьте /setup в группе"
    try:
        thread = await _create(app.bot, group, title)
    except TelegramAPIError as err:
        return f"тему создать не удалось: {err}"
    with app.db.session() as s:
        s.get(Topic, topic_id).thread_id = thread
    return ""


async def _fill_navigation(app: App, chat_id: int, topic_id: int, thread: int) -> None:
    with app.db.session() as s:
        items = [
            (t.title, t.thread_id)
            for t in s.scalars(
                select(Topic)
                .where(Topic.thread_id.is_not(None), Topic.id != topic_id)
                .order_by(Topic.position)
            )
        ]
        rules = settings.get(s, "rules_text")
    short = str(chat_id).removeprefix("-100")
    lines = [f'<a href="https://t.me/c/{short}/{tid}">{e(title)}</a>' for title, tid in items]
    text = "<b>Темы группы</b>\n" + "\n".join(lines) + f"\n\n<b>Правила</b>\n{e(rules)}"
    try:
        msg = await app.bot.send_message(chat_id, text, message_thread_id=thread, parse_mode="HTML")
        await app.bot.pin_chat_message(chat_id, msg.message_id, disable_notification=True)
        await app.bot.close_forum_topic(chat_id, thread)
    except TelegramAPIError as err:
        log.warning("навигация заполнена не до конца: %s", err)
        return
    with app.db.session() as s:
        s.get(Topic, topic_id).pinned_message_id = msg.message_id


@router.message(Command("bind"))
async def bind(message: Message, command: CommandObject, app: App) -> None:
    """`/bind` внутри темы: выбрать, какой теме бота она соответствует; `/bind Название` — новая тема."""
    if not message.from_user or not app.can(message.from_user.id, "topics"):
        return
    thread = message.message_thread_id
    if not thread or not message.is_topic_message:
        await message.reply("Отправьте /bind внутри нужной темы, а не в общем чате.")
        return
    with app.db.session() as s:
        topics.ensure_defaults(s)
        if not (settings.get(s, "group_id") or app.env.group_id):
            settings.put(s, "group_id", message.chat.id)
        if command.args:
            t = topics.create_own(s, command.args)
            _attach(s, t, thread, message.from_user.id)
            text = f"Тема «{t.title}» привязана."
            rows = []
        else:
            rows = grid(
                [
                    btn(t.title, "bind", t.id, thread)
                    for t in s.scalars(select(Topic).order_by(Topic.position))
                ]
            )
            text = "Какая это тема? Если новая, отправьте <code>/bind Название</code>."
    await message.reply(
        text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
    )


def _attach(s, topic: Topic, thread: int, by: int) -> None:
    for other in s.scalars(select(Topic).where(Topic.thread_id == thread)):
        other.thread_id = None
    topic.thread_id, topic.broken = thread, ""
    audit.record(s, by, "topic.edit", topic.title)


@router.callback_query(Act.filter(F.act == "bind"), F.message.chat.type == "supergroup")
async def bind_pressed(q: CallbackQuery, callback_data: Act, app: App) -> None:
    if not app.can(q.from_user.id, "topics"):
        await q.answer("Недостаточно прав.", show_alert=True)
        return
    with app.db.session() as s:
        t = s.get(Topic, callback_data.id)
        if t is None:
            await q.answer("Темы уже нет.")
            return
        _attach(s, t, int(callback_data.arg), q.from_user.id)
        title = t.title
    await q.answer("Привязано")
    await q.message.edit_text(f"Тема «{title}» привязана.")


# --- панель ---


@screen("tops", "topics")
async def topic_list(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        topics.ensure_defaults(s)
        rows = [
            [btn(f"{'✅' if t.thread_id else '⚠️' if t.broken else '▫️'} {t.title}", "top", t.id)]
            for t in s.scalars(select(Topic).order_by(Topic.position))
        ]
    text = "<b>Темы</b>\n✅ есть в группе · ▫️ ещё не создана · ⚠️ удалена в группе\n\nСоздать недостающие: /setup в группе. Привязать свою: /bind внутри темы."
    return Page(text, [*rows, [btn("➕ Новая тема", "topnew")], [btn("‹ В пульт", "adm")]])


@screen("topnew", "topics")
async def topic_new(ctx: Ctx) -> Page:
    return await ctx.ask("topnew", "Как назвать тему?", ("tops",))


@reply("topnew", "topics")
async def topic_create(ctx: Ctx) -> Page | str:
    title = (ctx.message.text or "").strip()
    if not 1 <= len(title) <= 128:
        return "Название от 1 до 128 знаков."
    with ctx.app.db.session() as s:
        group = settings.get(s, "group_id") or ctx.app.env.group_id
    thread = None
    if group:
        try:
            thread = await _create(ctx.app.bot, group, title)
        except TelegramAPIError as err:
            return f"Создать тему не удалось: {err}"
    with ctx.app.db.session() as s:
        t = topics.create_own(s, title)
        t.thread_id = thread
        audit.record(s, ctx.user_id, "topic.edit", title)
        ctx.id = t.id
    await ctx.state.clear()
    return await topic_card(ctx)


@screen("top", "topics")
async def topic_card(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        t = s.get(Topic, ctx.id)
        if t is None:
            return "Темы уже нет."
        if ctx.arg == "kind":
            t.kind = {"auto": "mixed", "mixed": "single", "single": "auto"}[t.kind]
            audit.record(s, ctx.user_id, "topic.edit", t.title, kind=t.kind)
        elif ctx.arg == "post":
            t.postable = not t.postable
        s.flush()
        now_kind = "без пометки источника" if topics.is_single(s, t) else "с пометкой источника"
        pinned = [x.title for x in topics.pinned_sources(s, t.id)]
        lines = [
            f"<b>{e(t.title)}</b>",
            f"Вид: {KINDS[t.kind]}. Сейчас посты выходят {now_kind}.",
            "Закреплённые источники: " + (e(", ".join(pinned)) if pinned else "нет"),
            "Ключевые слова: " + (e(", ".join(t.keywords)) if t.keywords else "только встроенные правила"),
            f"Бот пишет в тему: {'да' if t.postable else 'нет'}",
        ]
        if t.broken:
            lines.append(f"⚠️ {e(t.broken)}")
        rows = [
            [btn("🔁 Сменить вид", "top", t.id, "kind"), btn("🔤 Ключевые слова", "topkw", t.id)],
            [btn("🔇 Не писать сюда" if t.postable else "🔈 Писать сюда", "top", t.id, "post")],
        ]
        if len(pinned) == 1 and t.thread_id:
            rows.append([btn("📌 Закрепить ссылку на сообщество", "toppin", t.id)])
    return Page("\n".join(lines), [*rows, [btn("‹ К темам", "tops")]])


@screen("topkw", "topics")
async def ask_keywords(ctx: Ctx) -> Page:
    return await ctx.ask(
        "topkw",
        "Пришлите слова через запятую. Форма слова не важна: «корова» найдёт и «коровы». Чтобы очистить, пришлите минус: -",
        ("top", ctx.id),
        id=ctx.id,
    )


@reply("topkw", "topics")
async def save_keywords(ctx: Ctx) -> Page | str:
    text = (ctx.message.text or "").strip()
    with ctx.app.db.session() as s:
        t = s.get(Topic, ctx.id)
        t.keywords = [] if text == "-" else [w.strip()[:60] for w in text.split(",") if w.strip()][:100]
    await ctx.state.clear()
    return await topic_card(ctx)


@screen("toppin", "topics")
async def pin_source(ctx: Ctx) -> str:
    """В теме одного сообщества ссылка на него стоит один раз — в закрепе."""
    with ctx.app.db.session() as s:
        t = s.get(Topic, ctx.id)
        [src] = topics.pinned_sources(s, t.id)
        group, thread = settings.get(s, "group_id") or ctx.app.env.group_id, t.thread_id
        text = f'Сюда попадают посты сообщества <a href="{e(src.url)}">{e(src.title)}</a>.'
    try:
        msg = await ctx.app.bot.send_message(group, text, message_thread_id=thread, parse_mode="HTML")
        await ctx.app.bot.pin_chat_message(group, msg.message_id, disable_notification=True)
    except TelegramAPIError as err:
        return f"Не получилось: {err}"
    with ctx.app.db.session() as s:
        s.get(Topic, ctx.id).pinned_message_id = msg.message_id
    return "Закрепил"
