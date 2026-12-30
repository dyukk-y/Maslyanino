"""Реклама: заявка клиента и карточка для админа. Бот рекламу никуда не публикует."""

from aiogram.types import InlineKeyboardMarkup, InputMediaPhoto
from sqlalchemy import select

from vestnik.bot.ui import Ctx, Page, btn, e, reply, screen
from vestnik.bot.user.listings import CANCEL, MENU, _text, add_photo, photo_step, step
from vestnik.config import TZ
from vestnik.db.models import AdRequest
from vestnik.services import adrequests, settings

FILTERS = {
    "open": "Открытые",
    "new": "Новые",
    "work": "В работе",
    "clarify": "Уточняем",
    "done": "Готовые",
    "rejected": "Отклонённые",
}


# --- клиент ---


@screen("adv")
async def terms(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        text = settings.get(s, "ad_terms")
        mine = list(
            s.scalars(
                select(AdRequest)
                .where(AdRequest.user_id == ctx.user_id)
                .order_by(AdRequest.id.desc())
                .limit(5)
            )
        )
    lines = [
        f"№{r.id} · {adrequests.STATUS[r.status]} · {e(r.subject[:50])}"
        + (f"\nПричина: {e(r.reason)}" if r.reason else "")
        for r in mine
    ]
    own = "\n\n<b>Ваши заявки</b>\n" + "\n".join(lines) if lines else ""
    return Page(f"<b>Реклама</b>\n\n{e(text)}{own}", [[btn("📝 Оставить заявку", "adnew")], MENU])


@screen("adnew")
async def start(ctx: Ctx) -> Page:
    ctx.data = {}
    return await step(
        ctx, "ad1", "Шаг 1 из 5. Что рекламируем? Коротко: название и чем занимаетесь.", photos=[]
    )


@reply("ad1")
async def subject(ctx: Ctx) -> Page | str:
    value = _text(ctx)
    if not 3 <= len(value) <= 200:
        return "Напишите от 3 до 200 знаков."
    return await step(ctx, "ad2", "Шаг 2 из 5. Пришлите текст рекламы.", subject=value)


@reply("ad2")
async def text(ctx: Ctx) -> Page | str:
    value = _text(ctx)
    if not 10 <= len(value) <= 3000:
        return "Напишите от 10 до 3000 знаков."
    add_photo(ctx)
    return await step(
        ctx, "ad3", "Шаг 3 из 5. Пришлите картинки, до 5 штук.", [btn("Дальше ›", "ad4")], text=value
    )


@reply("ad3")
async def photo(ctx: Ctx) -> Page | None | str:
    return await photo_step(ctx, "ad3", "ad4")


@screen("ad4")
async def dates(ctx: Ctx) -> Page | str:
    if not ctx.data.get("text"):
        return "Заявка устарела. Начните заново."
    return await step(ctx, "ad4", "Шаг 4 из 5. На какие даты хотите рекламу?")


@reply("ad4")
async def contact(ctx: Ctx) -> Page:
    return await step(ctx, "ad5", "Шаг 5 из 5. Как с вами связаться?", dates=_text(ctx)[:200])


@reply("ad5")
async def preview(ctx: Ctx) -> Page | str:
    value = _text(ctx)[:200]
    if len(value) < 3:
        return "Нужен телефон или ник."
    await step(ctx, "ad6", "", contact=value)
    d = ctx.data
    text = f"<b>Проверьте заявку</b>\n\n<b>Что:</b> {e(d['subject'])}\n<b>Текст:</b> {e(d['text'])}\n<b>Картинок:</b> {len(d['photos'])}\n<b>Даты:</b> {e(d['dates'])}\n<b>Контакт:</b> {e(value)}"
    return Page(text, [[btn("✅ Отправить", "adsend")], [btn("✏️ Заполнить заново", "adnew")], CANCEL])


@reply("ad6")
async def wait_button(ctx: Ctx) -> str:
    return "Нажмите «Отправить» или «Отмена»."


@screen("adsend")
async def send(ctx: Ctx) -> Page | str:
    d = ctx.data
    if not d.get("contact"):
        return "Уже отправлено."
    try:
        with ctx.app.db.session() as s:
            row = adrequests.create(
                s,
                ctx.user_id,
                subject=d["subject"],
                text=d["text"],
                photos=d["photos"],
                dates=d["dates"],
                contact=d["contact"],
            )
            page = _card(row)
            number = row.id
    except adrequests.TooMany:
        return Page("У вас уже 5 открытых заявок. Дождитесь ответа по ним.", [MENU])
    await ctx.app.tell_staff("ads", "💰 <b>Новая заявка</b>\n\n" + page.text, page.markup)
    return Page(f"Заявка №{number} у администратора. Напишу, когда статус изменится.", [MENU])


# --- админ ---


def _card(r: AdRequest) -> Page:
    text = (
        f"<b>Заявка №{r.id}</b> · {adrequests.STATUS[r.status]}\n{r.created_at.astimezone(TZ):%d.%m.%Y %H:%M}\n\n"
        f"<b>Что:</b> {e(r.subject)}\n<b>Текст:</b> {e(r.text[:2500])}\n<b>Картинок:</b> {len(r.photos)}\n"
        f"<b>Даты:</b> {e(r.dates)}\n<b>Контакт:</b> {e(r.contact)}"
    ) + (f"\n<b>Причина отказа:</b> {e(r.reason)}" if r.reason else "")
    targets = adrequests.NEXT[r.status]
    rows = []
    if "work" in targets:
        rows.append([btn("🛠 Взять в работу", "adgo", r.id, "work")])
    if "clarify" in targets or r.status == "clarify":
        rows.append([btn("💬 Уточнить", "adask", r.id)])
    rows.append([btn("📄 Получить готовый пост", "adpost", r.id)])
    if "done" in targets:
        rows.append([btn("✅ Опубликовано", "adgo", r.id, "done")])
    if "rejected" in targets:
        rows.append([btn("✖️ Отклонить", "adno", r.id)])
    return Page(text, [*rows, [btn("‹ К заявкам", "ads", 0, "open")]])


@screen("ads", "ads")
async def requests(ctx: Ctx) -> Page:
    status = ctx.arg or "open"
    with ctx.app.db.session() as s:
        items = [(r.id, r.subject, r.status) for r in adrequests.listing(s, status)]
    rows = [[btn(f"№{i} {adrequests.STATUS[st].split()[0]} {subj}"[:60], "ad", i)] for i, subj, st in items]
    filters = [btn(("✅ " if k == status else "") + t, "ads", 0, k) for k, t in FILTERS.items()]
    return Page(
        f"<b>Заявки на рекламу</b>\n{FILTERS.get(status, '')}: {len(items)}",
        [*rows, filters[:3], filters[3:], [btn("‹ В пульт", "adm")]],
    )


@screen("ad", "ads")
async def one(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        r = s.get(AdRequest, ctx.id)
        return _card(r) if r else "Заявка удалена."


async def _tell_client(ctx: Ctx, user_id: int, text: str, request_id: int, can_answer: bool = False) -> None:
    rows = [[btn("✍️ Ответить", "adre", request_id)]] if can_answer else []
    await ctx.app.tell(user_id, text, InlineKeyboardMarkup(inline_keyboard=rows))


@screen("adgo", "ads")
async def move(ctx: Ctx) -> Page | str:
    if ctx.arg not in ("work", "done"):
        return "Так сделать нельзя."
    with ctx.app.db.session() as s:
        r = adrequests.move(s, ctx.id, ctx.arg, ctx.user_id)
        if r is None:
            return "Заявку уже обработали."
        page, client = _card(r), r.user_id
    await _tell_client(
        ctx,
        client,
        f"Заявка на рекламу №{ctx.id}: " + ("взята в работу." if ctx.arg == "work" else "опубликована ✅"),
        ctx.id,
    )
    return page


@screen("adno", "ads")
async def ask_reason(ctx: Ctx) -> Page:
    return await ctx.ask("adno", "Напишите причину отказа. Её увидит клиент.", ("ad", ctx.id), id=ctx.id)


@reply("adno", "ads")
async def rejected(ctx: Ctx) -> Page | str:
    reason = _text(ctx)[:500]
    if not reason:
        return "Нужна причина."
    with ctx.app.db.session() as s:
        r = adrequests.move(s, ctx.id, "rejected", ctx.user_id, reason)
        if r is None:
            return "Заявку уже обработали."
        page, client = _card(r), r.user_id
    await ctx.state.clear()
    await _tell_client(ctx, client, f"Заявка на рекламу №{ctx.id} отклонена.\nПричина: {e(reason)}", ctx.id)
    return page


@screen("adask", "ads")
async def ask_question(ctx: Ctx) -> Page:
    return await ctx.ask(
        "adask", "Что уточнить? Сообщение уйдёт клиенту от имени бота.", ("ad", ctx.id), id=ctx.id
    )


@reply("adask", "ads")
async def question_sent(ctx: Ctx) -> Page | str:
    text = _text(ctx)[:1500]
    if not text:
        return "Нужен текст."
    with ctx.app.db.session() as s:
        r = s.get(AdRequest, ctx.id)
        if r is None or r.status in ("done", "rejected"):
            return "Заявка уже закрыта."
        if r.status != "clarify":
            adrequests.move(s, ctx.id, "clarify", ctx.user_id)
        r.admin_id = ctx.user_id
        client = r.user_id
        page = _card(r)
    await ctx.state.clear()
    await _tell_client(ctx, client, f"💬 Вопрос по заявке №{ctx.id}:\n{e(text)}", ctx.id, can_answer=True)
    page.toast = "Отправлено"
    return page


@screen("adre")
async def client_answer(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        r = s.get(AdRequest, ctx.id)
        if r is None or r.user_id != ctx.user_id:
            return "Заявка не найдена."
    return await ctx.ask("adre", "Напишите ответ администратору.", ("adv",), id=ctx.id)


@reply("adre")
async def client_answered(ctx: Ctx) -> Page | str:
    text = _text(ctx)[:1500]
    if not text:
        return "Нужен текст."
    with ctx.app.db.session() as s:
        r = s.get(AdRequest, ctx.id)
        if r is None or r.user_id != ctx.user_id:
            return "Заявка не найдена."
        admin = r.admin_id
    message, markup = (
        f"💬 Ответ клиента по заявке №{ctx.id}:\n{e(text)}",
        InlineKeyboardMarkup(inline_keyboard=[[btn("Открыть заявку", "ad", ctx.id)]]),
    )
    if admin and ctx.app.can(admin, "ads"):
        await ctx.app.tell(admin, message, markup)
    else:
        await ctx.app.tell_staff("ads", message, markup)
    await ctx.state.clear()
    return Page("Ответ передал.", [MENU])


@screen("adpost", "ads")
async def ready_post(ctx: Ctx) -> str:
    """Чистое сообщение без кнопок: админ сам пересылает его, куда нужно."""
    with ctx.app.db.session() as s:
        r = s.get(AdRequest, ctx.id)
        if r is None:
            return "Заявка удалена."
        text, photos = r.text, list(r.photos)
    bot, uid = ctx.app.bot, ctx.user_id
    if not photos:
        await bot.send_message(uid, text)
    elif len(text) > 1024:
        await bot.send_media_group(uid, [InputMediaPhoto(media=p) for p in photos]) if len(
            photos
        ) > 1 else await bot.send_photo(uid, photos[0])
        await bot.send_message(uid, text)
    elif len(photos) == 1:
        await bot.send_photo(uid, photos[0], caption=text)
    else:
        await bot.send_media_group(
            uid, [InputMediaPhoto(media=p, caption=text if i == 0 else None) for i, p in enumerate(photos)]
        )
    return "Готовый пост ниже. Перешлите его, куда нужно."
