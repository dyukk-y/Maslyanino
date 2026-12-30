"""Объявление по шагам, новость от жителя, «Мои объявления»."""

from datetime import timedelta

from vestnik.bot.ui import Ask, Ctx, Page, btn, e, grid, reply, screen
from vestnik.bot.user.menu import remember
from vestnik.config import TZ
from vestnik.db.models import now
from vestnik.publisher.render import compose, render
from vestnik.services import listings, settings

MENU = [btn("‹ Меню", "home")]
CANCEL = [btn("✖️ Отмена", "cancel")]
MAX_PHOTOS = 5
STATUS = {"review": "🕓 на проверке", "active": "✅ в группе", "expired": "⌛️ срок вышел"}


async def step(ctx: Ctx, handler: str, prompt: str, buttons: list | None = None, **more) -> Page:
    """Следующий шаг: всё собранное остаётся в состоянии."""
    data = {**ctx.data, **more, "handler": handler}
    await ctx.state.set_state(Ask.waiting)
    await ctx.state.set_data(data)
    ctx.data = data
    return Page(prompt, [*([buttons] if buttons else []), CANCEL])


def _text(ctx: Ctx) -> str:
    return (ctx.message.text or ctx.message.caption or "").strip()


def add_photo(ctx: Ctx) -> bool:
    photos = ctx.data.setdefault("photos", [])
    if ctx.message.photo and len(photos) < MAX_PHOTOS:
        photos.append(ctx.message.photo[-1].file_id)
        return True
    return False


async def photo_step(ctx: Ctx, handler: str, next_screen: str) -> Page | None | str:
    """Принимает фото по одному и альбомом: на альбом отвечаем один раз."""
    if not add_photo(ctx):
        return f"Нужно фото (не больше {MAX_PHOTOS}) или кнопка «Дальше»."
    album = ctx.message.media_group_id
    seen = album and ctx.data.get("album") == album
    page = await step(
        ctx,
        handler,
        "Фото принято. Пришлите ещё или нажмите «Дальше».",
        [btn("Дальше ›", next_screen)],
        album=album,
    )
    return None if seen else page


# --- объявление ---


@screen("lnew")
async def kind(ctx: Ctx) -> Page:
    return Page(
        "<b>Новое объявление</b>\nЧто у вас?",
        [*grid([btn(t, "lkind", 0, k) for k, (t, _, _) in listings.KINDS.items()]), MENU],
    )


@screen("lkind")
async def text(ctx: Ctx) -> Page | str:
    if ctx.arg not in listings.KINDS:
        return "Такого вида нет."
    ctx.data = {}
    return await step(
        ctx,
        "ltext",
        "Шаг 1 из 5. Напишите текст объявления: что, в каком состоянии, важные подробности.",
        kind=ctx.arg,
        photos=[],
    )


@reply("ltext")
async def got_text(ctx: Ctx) -> Page | str:
    value = _text(ctx)
    if not 10 <= len(value) <= 1500:
        return "Напишите от 10 до 1500 знаков."
    add_photo(ctx)
    return await step(
        ctx,
        "lphoto",
        f"Шаг 2 из 5. Пришлите фото, до {MAX_PHOTOS} штук.",
        [btn("Без фото" if not ctx.data["photos"] else "Дальше ›", "lprice")],
        text=value,
    )


@reply("lphoto")
async def got_photo(ctx: Ctx) -> Page | None | str:
    return await photo_step(ctx, "lphoto", "lprice")


@screen("lprice")
async def price(ctx: Ctx) -> Page | str:
    if not ctx.data.get("text"):
        return "Объявление устарело. Начните заново: /start"
    if ctx.data["kind"] in ("give", "lost", "found"):
        return await place(ctx)
    return await step(
        ctx,
        "lprice",
        "Шаг 3 из 5. Какая цена? Например: 3000 ₽ или «договорная».",
        [btn("Пропустить", "lplace")],
    )


@reply("lprice")
async def got_price(ctx: Ctx) -> Page | str:
    ctx.data["price"] = _text(ctx)[:60]
    return await place(ctx)


@screen("lplace")
async def place(ctx: Ctx) -> Page | str:
    if not ctx.data.get("text"):
        return "Объявление устарело. Начните заново: /start"
    return await step(
        ctx,
        "lplace",
        "Шаг 4 из 5. Где это? Посёлок, село или район.",
        [btn("Маслянино", "lcontact", 0, "m"), btn("Пропустить", "lcontact")],
    )


@reply("lplace")
async def got_place(ctx: Ctx) -> Page | str:
    ctx.data["place"] = _text(ctx)[:80]
    return await contact(ctx)


@screen("lcontact")
async def contact(ctx: Ctx) -> Page | str:
    if not ctx.data.get("text"):
        return "Объявление устарело. Начните заново: /start"
    if ctx.arg == "m":
        ctx.data["place"] = "Маслянино"
    return await step(
        ctx,
        "lcontact",
        "Шаг 5 из 5. Как с вами связаться? Напишите телефон или ник. Его увидят все в группе.",
        [btn("Мой ник в Telegram", "lprev", 0, "me")],
    )


@reply("lcontact")
async def got_contact(ctx: Ctx) -> Page | str:
    value = _text(ctx)[:100]
    if len(value) < 3:
        return "Нужен телефон или ник, иначе вам не ответят."
    ctx.data["contact"] = value
    return await preview(ctx)


@screen("lprev")
async def preview(ctx: Ctx) -> Page | str:
    d = ctx.data
    if not d.get("text"):
        return "Объявление устарело. Начните заново: /start"
    if ctx.arg == "me":
        chat = await ctx.app.bot.get_chat(ctx.user_id)
        if not chat.username:
            page = await step(ctx, "lcontact", "У вас нет ника в Telegram. Напишите телефон.")
            return page
        d["contact"] = f"@{chat.username}"
    full = listings.listing_text(d["text"], d.get("price", ""), d.get("place", ""), d.get("contact", ""))
    html = render(*compose(full, full=True), [], bool(d["photos"]))
    await step(ctx, "lready", "")
    photos = f"\n<i>Фото: {len(d['photos'])}</i>" if d["photos"] else ""
    return Page(
        f"<b>Так увидят в группе:</b>\n\n{html}{photos}",
        [
            [btn("✅ Отправить на проверку", "lsend")],
            [btn("✏️ Заполнить заново", "lkind", 0, d["kind"])],
            CANCEL,
        ],
    )


@reply("lready")
async def ready(ctx: Ctx) -> str:
    return "Нажмите «Отправить на проверку» или «Отмена»."


@screen("lsend")
async def send(ctx: Ctx) -> Page | str:
    d = ctx.data
    if not d.get("text"):
        return "Уже отправлено."
    try:
        with ctx.app.db.session() as s:
            row = listings.submit(
                s,
                ctx.user_id,
                d["kind"],
                d["text"],
                d["photos"],
                d.get("price", ""),
                d.get("place", ""),
                d.get("contact", ""),
            )
            post_id = row.post_id
            days = settings.get(s, "listing_days")
    except listings.Refused as err:
        return Page(e(err), [MENU])
    await notify_moderators(ctx, post_id, "📢 Новое объявление от жителя")
    return Page(
        f"Отправил на проверку. Когда модератор одобрит, объявление выйдет в группе и провисит {days} дней.",
        [[btn("📋 Мои объявления", "mine")], MENU],
    )


async def notify_moderators(ctx: Ctx, post_id: int, title: str) -> None:
    from aiogram.types import InlineKeyboardMarkup

    await ctx.app.tell_staff(
        "posts.decide",
        f"{title}, пост №{post_id}",
        InlineKeyboardMarkup(inline_keyboard=[[btn("Открыть", "mcard", post_id)]]),
    )


# --- мои объявления ---


@screen("mine")
async def mine(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        items = listings.mine(s, ctx.user_id)
        lines, rows = [], []
        for x in items:
            until = (
                f", до {x.expires_at.astimezone(TZ):%d.%m}" if x.status == "active" and x.expires_at else ""
            )
            lines.append(f"№{x.id} · {STATUS[x.status]}{until}\n{e(x.text[:80])}")
            buttons = [btn(f"№{x.id} {listings.KINDS[x.kind][2]}", "lclose", x.id)]
            if x.status in ("active", "expired"):
                buttons.append(btn("🔄 Продлить", "lpro", x.id))
            if listings.can_bump(x):
                buttons.append(btn("⬆️ Поднять", "lbump", x.id))
            rows.append(buttons)
    return Page(
        "<b>Мои объявления</b>\n\n" + ("\n\n".join(lines) or "Пока ни одного."),
        [*rows, [btn("➕ Новое", "lnew")], MENU],
    )


@screen("lclose")
async def close(ctx: Ctx) -> Page | str:
    if not await listings.close(ctx.app, ctx.id, ctx.user_id):
        return "Объявление уже закрыто."
    page = await mine(ctx)
    page.toast = "Закрыто"
    return page


@screen("lpro")
async def prolong(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        if not listings.prolong(s, ctx.id, ctx.user_id):
            return "Это объявление продлить нельзя."
        until = now() + timedelta(days=settings.get(s, "listing_days"))
    page = await mine(ctx)
    page.toast = f"Продлено до {until.astimezone(TZ):%d.%m}"
    return page


@screen("lbump")
async def bump(ctx: Ctx) -> str:
    return await listings.bump(ctx.app, ctx.id, ctx.user_id)


# --- новость от жителя ---


@screen("news")
async def news(ctx: Ctx) -> Page:
    ctx.data = {}
    return await step(
        ctx,
        "ntext",
        "Напишите, что случилось: где, когда, что известно. В группе ваше имя не покажут, его увидит только модератор.",
        photos=[],
    )


@reply("ntext")
async def news_text(ctx: Ctx) -> Page | str:
    value = _text(ctx)
    if not 10 <= len(value) <= 3000:
        return "Напишите от 10 до 3000 знаков."
    add_photo(ctx)
    return await step(
        ctx, "nphoto", "Есть фото? Пришлите или отправляйте так.", [btn("✅ Отправить", "nsend")], text=value
    )


@reply("nphoto")
async def news_photo(ctx: Ctx) -> Page | None | str:
    page = await photo_step(ctx, "nphoto", "nsend")
    if isinstance(page, Page):
        page.text, page.rows[0] = (
            "Фото принято. Пришлите ещё или отправляйте.",
            [btn("✅ Отправить", "nsend")],
        )
    return page


@screen("nsend")
async def news_send(ctx: Ctx) -> Page | str:
    d = ctx.data
    if not d.get("text"):
        return "Уже отправлено."
    try:
        with ctx.app.db.session() as s:
            post_id = listings.submit_news(s, ctx.user_id, d["text"], d["photos"]).id
    except listings.Refused as err:
        return Page(e(err), [MENU])
    await notify_moderators(ctx, post_id, "📰 Новость от жителя")
    return Page("Спасибо! Модератор проверит новость, и я напишу, что решили.", [MENU])


__all__ = ["remember"]
