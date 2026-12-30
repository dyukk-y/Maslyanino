"""Правка справочника."""

from datetime import datetime

from vestnik.bot.ui import Ctx, Page, btn, e, reply, screen
from vestnik.config import TZ
from vestnik.db.models import DirectoryEntry
from vestnik.services import audit, directory

FORMAT = "Пришлите четыре строки:\n1. Название\n2. Телефон (или -)\n3. Адрес, часы работы (или -)\n4. Ссылка на официальную страницу, откуда взяты данные"


@screen("dadm", "directory.edit")
async def sections(ctx: Ctx) -> Page:
    if ctx.arg not in directory.SECTIONS:
        return Page(
            "<b>Справочник: правка</b>",
            [*[[btn(t, "dadm", 0, k)] for k, t in directory.SECTIONS.items()], [btn("‹ В пульт", "adm")]],
        )
    with ctx.app.db.session() as s:
        rows = [
            [btn(f"✏️ {x.name}"[:50], "dedit", x.id), btn("🗑", "ddel", x.id)]
            for x in directory.entries(s, ctx.arg)
        ]
    return Page(
        f"<b>{directory.SECTIONS[ctx.arg]}</b>",
        [*rows, [btn("➕ Добавить", "dadd", 0, ctx.arg)], [btn("‹ Назад", "dadm")]],
    )


@screen("dadd", "directory.edit")
async def add(ctx: Ctx) -> Page:
    return await ctx.ask("dsave", FORMAT, ("dadm", 0, ctx.arg), section=ctx.arg)


@screen("dedit", "directory.edit")
async def edit(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        x = s.get(DirectoryEntry, ctx.id)
        if x is None:
            return "Запись удалена."
        current = "\n".join(v or "-" for v in (x.name, x.phone, x.details, x.url))
        section = x.section
    return await ctx.ask(
        "dsave",
        f"{FORMAT}\n\nСейчас:\n<code>{e(current)}</code>",
        ("dadm", 0, section),
        section=section,
        id=ctx.id,
    )


@reply("dsave", "directory.edit")
async def save(ctx: Ctx) -> Page | str:
    try:
        values = directory.parse(ctx.message.text or "")
    except ValueError as err:
        return str(err)
    with ctx.app.db.session() as s:
        x = s.get(DirectoryEntry, ctx.id) if ctx.id else None
        if x is None:
            x = DirectoryEntry(section=ctx.data["section"], name="")
            s.add(x)
        for k, v in values.items():
            setattr(x, k, v)
        x.checked_on = f"{datetime.now(TZ):%d.%m.%Y}"
        audit.record(s, ctx.user_id, "directory", x.name)
    await ctx.state.clear()
    ctx.arg = ctx.data["section"]
    return await sections(ctx)


@screen("ddel", "directory.edit")
async def delete(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        x = s.get(DirectoryEntry, ctx.id)
        if x is None:
            return "Уже удалена."
        ctx.arg = x.section
        audit.record(s, ctx.user_id, "directory", x.name, deleted=True)
        s.delete(x)
    return await sections(ctx)
