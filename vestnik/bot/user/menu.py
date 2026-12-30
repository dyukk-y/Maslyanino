"""Личка жителя: меню, поиск, подписки, справочник, свои данные."""

import re

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy import delete, select, update

from vestnik.bot.context import App
from vestnik.bot.ui import Ctx, Page, Rows, btn, e, grid, link, reply, screen, show
from vestnik.config import TZ
from vestnik.db.models import (
    AdRequest,
    DirectoryEntry,
    Listing,
    Notice,
    Post,
    Publication,
    Role,
    Subscription,
    User,
)
from vestnik.services import directory, search, settings, subscriptions
from vestnik.services.sources import split_links
from vestnik.services.topics import postable

router = Router(name="user-menu")
router.message.filter(F.chat.type == "private")
fallback = Router(name="user-fallback")
fallback.message.filter(F.chat.type == "private")
HOME = ("home",)


def remember(app: App, user) -> None:
    with app.db.session() as s:
        row = s.get(User, user.id)
        if row is None:
            s.add(User(id=user.id, name=user.full_name[:100]))
        else:
            row.name, row.blocked = user.full_name[:100], False


@router.message(CommandStart())
async def start(message: Message, app: App, state: FSMContext) -> None:
    await state.clear()
    remember(app, message.from_user)
    await show(message, await home(Ctx(app, message.from_user.id, state)))


@router.message(Command("id"))
async def my_id(message: Message) -> None:
    await message.answer(f"Ваш ID: <code>{message.from_user.id}</code>", parse_mode="HTML")


@router.message(Command("help"))
async def cmd_help(message: Message, app: App, state: FSMContext) -> None:
    await state.clear()
    await show(message, await help_page(Ctx(app, message.from_user.id, state)))


@screen("home")
async def home(ctx: Ctx) -> Page:
    rows = [
        [btn("🔍 Найти", "find"), btn("📢 Подать объявление", "lnew")],
        [btn("📰 Сообщить новость", "news"), btn("🔔 Подписки", "subs")],
        [btn("📒 Справочник", "dir"), btn("📋 Мои объявления", "mine")],
        [btn("💰 Реклама", "adv"), btn("❓ Помощь", "help")],
    ]
    if ctx.app.can(ctx.user_id, "posts.view"):
        rows.append([btn("🎛 Пульт", "adm")])
    return Page(
        "<b>Вестник Маслянино</b>\n\nНовости, объявления и помощь жителям округа.\nВыберите кнопку или просто напишите вопрос.",
        rows,
    )


@screen("help")
async def help_page(ctx: Ctx) -> Page:
    text = (
        "<b>Что умеет бот</b>\n\n"
        "🔍 <b>Найти</b> — поиск по новостям и объявлениям. Можно просто написать: «отключение света» или «корова».\n"
        "📢 <b>Подать объявление</b> — бот спросит всё по шагам. Перед выходом объявление проверит модератор.\n"
        "📰 <b>Сообщить новость</b> — в группе ваше имя не покажут.\n"
        "🔔 <b>Подписки</b> — бот напишет, когда выйдет нужное.\n"
        "📒 <b>Справочник</b> — телефоны служб.\n\n"
        "В группе ответьте на плохое сообщение командой /report, и его увидит модератор."
    )
    return Page(
        text,
        [
            [btn("🙈 Пост про меня — уберите", "about")],
            [btn("🗑 Удалить мои данные", "wipe")],
            [btn("‹ Меню", *HOME)],
        ],
    )


# --- поиск и вопрос ---

PERIODS = {0: "за всё время", 7: "за неделю", 30: "за месяц"}


@screen("find")
async def ask_query(ctx: Ctx) -> Page:
    return await ctx.ask(
        "find", "Что ищем? Напишите слово или вопрос, например: «корова» или «когда включат воду».", HOME
    )


@reply("find")
async def found(ctx: Ctx) -> Page:
    return await results(ctx, (ctx.message.text or ctx.message.caption or "").strip()[:200])


@screen("fpage")
async def found_page(ctx: Ctx) -> Page | str:
    query = ctx.data.get("query")
    if not query:
        return "Поиск устарел. Напишите вопрос ещё раз."
    topic, days = (int(x) for x in ctx.arg.split("-"))
    return await results(ctx, query, topic, days, ctx.id)


@screen("ftopic")
async def found_topics(ctx: Ctx) -> Page | str:
    query = ctx.data.get("query")
    if not query:
        return "Поиск устарел. Напишите вопрос ещё раз."
    await ctx.state.set_data({"handler": "find", "query": query})
    with ctx.app.db.session() as s:
        rows = grid([btn(t.title, "fpage", 0, f"{t.id}-{ctx.arg}") for t in postable(s)])
    return Page("В какой теме искать?", [[btn("Во всех", "fpage", 0, f"0-{ctx.arg}")], *rows])


async def results(ctx: Ctx, query: str, topic_id: int = 0, days: int = 0, offset: int = 0) -> Page:
    """Отвечает только тем, что есть в базе и справочнике, со ссылкой и датой."""
    size = 5
    with ctx.app.db.session() as s:
        posts = search.find(s, query, topic_id or None, days or None, size + 1, offset)
        group = settings.get(s, "group_id") or ctx.app.env.group_id
        lines = []
        for p in posts[:size]:
            pub = s.scalar(select(Publication).where(Publication.post_id == p.id))
            url = subscriptions.post_link(pub, p, group)
            title = e(p.title[:120])
            head = f'<a href="{e(url)}">{title}</a>' if url else f"<b>{title}</b>"
            body = e(p.body[:160]) + ("…" if len(p.body) > 160 else "")
            lines.append(f"{p.published_at.astimezone(TZ):%d.%m.%Y} · {head}\n{body}")
        contacts = [entry_text(x) for x in directory.find(s, query)] if not offset and not topic_id else []
    parts = []
    if contacts:
        parts.append("<b>Из справочника</b>\n" + "\n\n".join(contacts))
    if lines:
        parts.append("<b>Нашёл в базе</b>\n" + "\n\n".join(lines))
    if not parts:
        parts.append(
            "По этому запросу в базе ничего нет. Попробуйте другое слово или спросите в группе, в теме «Вопрос-ответ»."
        )
    rows: Rows = []
    nav = []
    if offset:
        nav.append(btn("‹", "fpage", max(offset - size, 0), f"{topic_id}-{days}"))
    if len(posts) > size:
        nav.append(btn("Ещё ›", "fpage", offset + size, f"{topic_id}-{days}"))
    if posts or topic_id or days:
        rows += [
            nav,
            [
                btn("🗂 Тема", "ftopic", 0, days),
                *[
                    btn(("✅ " if d == days else "") + t, "fpage", 0, f"{topic_id}-{d}")
                    for d, t in PERIODS.items()
                    if d
                ],
            ],
        ]
    # запрос живёт в состоянии: следующее сообщение тоже считаем поиском
    from vestnik.bot.ui import Ask

    await ctx.state.set_state(Ask.waiting)
    await ctx.state.set_data({"handler": "find", "query": query})
    return Page("\n\n".join(parts), [*rows, [btn("‹ Меню", *HOME)]])


# --- подписки ---


@screen("subs")
async def subs(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        user = s.get(User, ctx.user_id) or User(id=ctx.user_id, name=ctx.name)
        s.add(user)
        s.flush()
        if ctx.arg.startswith("t-"):
            subscriptions.toggle_topic(s, ctx.user_id, ctx.arg[2:])
        elif ctx.arg == "del":
            s.execute(
                delete(Subscription).where(Subscription.id == ctx.id, Subscription.user_id == ctx.user_id)
            )
        elif ctx.arg == "digest":
            user.digest = {"off": "morning", "morning": "evening", "evening": "off"}[user.digest]
        elif ctx.arg == "quiet":
            user.quiet_from, user.quiet_to = {(23, 7): (22, 8), (22, 8): (0, 0)}.get(
                (user.quiet_from, user.quiet_to), (23, 7)
            )
        s.flush()
        mine = subscriptions.of(s, ctx.user_id)
        chosen = {x.value for x in mine if x.kind == "topic"}
        rows = grid(
            [btn(("✅ " if t.key in chosen else "") + t.title, "subs", 0, f"t-{t.key}") for t in postable(s)]
        )
        rows += [[btn(f"✖️ {x.value}", "subs", x.id, "del")] for x in mine if x.kind == "word"]
        digest = {
            "off": "сразу, как вышло",
            "morning": "дайджест утром, в 8:00",
            "evening": "дайджест вечером, в 19:00",
        }[user.digest]
        quiet = (
            f"с {user.quiet_from}:00 до {user.quiet_to}:00"
            if user.quiet_from != user.quiet_to
            else "выключены"
        )
    rows += [
        [btn("➕ Добавить слово", "subword")],
        [btn(f"📬 {digest}", "subs", 0, "digest")],
        [btn(f"🌙 Тихие часы: {quiet}", "subs", 0, "quiet")],
    ]
    return Page(
        "<b>Подписки</b>\nВыберите темы или добавьте свои слова. Бот напишет, когда выйдет подходящий пост.",
        [*rows, [btn("‹ Меню", *HOME)]],
    )


@screen("subword")
async def ask_word(ctx: Ctx) -> Page:
    return await ctx.ask(
        "subword", "Напишите слова через запятую, например: корова, аренда, отключение", ("subs",)
    )


@reply("subword")
async def save_word(ctx: Ctx) -> Page | str:
    remember(ctx.app, ctx.message.from_user)
    with ctx.app.db.session() as s:
        added = subscriptions.add_words(s, ctx.user_id, ctx.message.text or "")
    if not added:
        return f"Не добавил: слово слишком короткое, уже есть или их больше {subscriptions.MAX_SUBS}."
    await ctx.state.clear()
    ctx.arg = ""
    return await subs(ctx)


# --- справочник ---


def entry_text(x: DirectoryEntry) -> str:
    lines = [f"<b>{e(x.name)}</b>"]
    lines += [e(v) for v in (x.phone, x.details) if v]
    if x.url:
        lines.append(
            f'<a href="{e(x.url)}">Официальная страница</a>'
            + (f", проверено {e(x.checked_on)}" if x.checked_on else "")
        )
    return "\n".join(lines)


@screen("dir")
async def directory_page(ctx: Ctx) -> Page:
    if ctx.arg in directory.SECTIONS:
        with ctx.app.db.session() as s:
            items = [entry_text(x) for x in directory.entries(s, ctx.arg)]
        text = f"<b>{directory.SECTIONS[ctx.arg]}</b>\n\n" + (
            "\n\n".join(items)[:3800] or "Здесь пока пусто: проверенных данных ещё нет."
        )
        return Page(text, [[btn("‹ Справочник", "dir")]])
    return Page(
        "<b>Справочник</b>",
        [*[[btn(t, "dir", 0, k)] for k, t in directory.SECTIONS.items()], [btn("‹ Меню", *HOME)]],
    )


# --- «пост про меня» и свои данные ---


@screen("about")
async def about_me(ctx: Ctx) -> Page:
    return await ctx.ask(
        "about",
        "Пришлите ссылку на пост в группе или перескажите его. Модератор увидит просьбу и уберёт пост.",
        ("help",),
    )


@reply("about")
async def about_sent(ctx: Ctx) -> Page | str:
    from aiogram.types import InlineKeyboardMarkup

    text = (ctx.message.text or ctx.message.caption or "").strip()
    if not text:
        return "Нужен текст или ссылка."
    post_id = None
    if m := re.search(r"t\.me/(?:c/\d+|\w+)/(?:\d+/)?(\d+)", text):
        with ctx.app.db.session() as s:
            for pub in s.scalars(
                select(Publication).where(Publication.sent_at.is_not(None)).order_by(Publication.id.desc())
            ):
                if int(m[1]) in (pub.message_ids or []):
                    post_id = pub.post_id
                    break
    rows = [[btn("🗑 Убрать пост", "fgo", post_id, ctx.user_id)]] if post_id else []
    note = f"Это пост №{post_id}." if post_id else "Пост по ссылке не определён: найдите его вручную."
    await ctx.app.tell_staff(
        "posts.decide",
        f"🙈 <b>Просят убрать пост</b>\n{e(text[:1000])}\n\n{note}",
        InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await ctx.state.clear()
    return Page("Просьбу передал модератору. Напишу, когда пост уберут.", [[btn("‹ Меню", *HOME)]])


@screen("wipe")
async def wipe(ctx: Ctx) -> Page:
    if ctx.arg != "yes":
        return Page(
            "Удалить ваши подписки, объявления, заявки и всё, что бот о вас хранит? Объявления в группе будут закрыты.",
            [[btn("🗑 Да, удалить", "wipe", 0, "yes")], [btn("‹ Назад", "help")]],
        )
    from vestnik.services import listings

    with ctx.app.db.session() as s:
        ids = [x.id for x in listings.mine(s, ctx.user_id)]
    for i in ids:
        await listings.close(ctx.app, i, ctx.user_id)
    with ctx.app.db.session() as s:
        for model in (Subscription, Notice, Listing, AdRequest):
            s.execute(delete(model).where(model.user_id == ctx.user_id))
        s.execute(update(Post).where(Post.author_id == ctx.user_id).values(author_id=None))
        user = s.get(User, ctx.user_id)
        if user and user.role == Role.USER:
            s.delete(user)
    return Page("Ваши данные удалены.", [[btn("‹ Меню", *HOME)]])


# --- всё остальное ---


@fallback.message()
async def anything(message: Message, app: App, state: FSMContext) -> None:
    """Просто текст: у админа ссылка — новый источник, у всех остальное — поиск."""
    remember(app, message.from_user)
    ctx = Ctx(app, message.from_user.id, state, message=message, name=message.from_user.full_name)
    text = message.text or message.caption or ""
    if text.startswith("/"):
        await message.answer("Такой команды нет. Меню: /start")
        return
    if split_links(text) and app.can(message.from_user.id, "sources"):
        from vestnik.bot.admin.sources import add_links

        page = await add_links(ctx)
    elif text.strip():
        page = await results(ctx, text.strip()[:200])
    else:
        page = await home(ctx)
    if isinstance(page, str):
        await message.answer(e(page), parse_mode="HTML")
    else:
        await show(message, page)


__all__ = ["fallback", "home", "link", "router"]
