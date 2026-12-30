"""Источники: добавить ссылкой, настроить, кандидаты, выгрузка и загрузка списка."""

from aiogram.types import BufferedInputFile
from sqlalchemy import func, select

from vestnik.bot.admin.topics import ensure_thread
from vestnik.bot.ui import Ctx, Page, btn, e, grid, link, reply, screen
from vestnik.collectors.base import PLATFORM_NAMES, CollectError
from vestnik.db.models import Candidate, Source, now
from vestnik.publisher.render import compose
from vestnik.services import audit, sources, topics

BACK = ("adm",)
STATUS = {
    "ok": "✅ вышло бы",
    "review": "🧑‍⚖️ на проверку",
    "rejected": "🗑 отсеяно",
    "forbidden": "⛔️ запрещено",
    "duplicate": "♻️ повтор",
}
INTERVALS = {5: "5 мин", 15: "15 мин", 30: "30 мин", 60: "1 час", 180: "3 часа", 360: "6 часов"}
PER_PAGE = 12


@screen("srcs", "sources")
async def source_list(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        total = s.scalar(select(func.count(Source.id)))
        items = list(s.scalars(select(Source).order_by(Source.title).limit(PER_PAGE).offset(ctx.id)))
        fresh = s.scalar(
            select(func.count(Candidate.id)).where(Candidate.status == "new", Candidate.mentions >= 2)
        )
        rows = [
            [
                btn(
                    f"{'⚠️' if x.last_error else '▶️' if x.enabled else '⏸'} {PLATFORM_NAMES[x.platform]} · {x.title}"[
                        :60
                    ],
                    "src",
                    x.id,
                )
            ]
            for x in items
        ]
    nav = []
    if ctx.id:
        nav.append(btn("‹", "srcs", max(ctx.id - PER_PAGE, 0)))
    if ctx.id + PER_PAGE < total:
        nav.append(btn("›", "srcs", ctx.id + PER_PAGE))
    text = f"<b>Источники: {total}</b>\n▶️ работает · ⏸ на паузе · ⚠️ ошибка\n\nЧтобы добавить, пришлите ссылку или сразу список ссылок."
    return Page(
        text,
        [
            *rows,
            nav,
            [btn("➕ Добавить", "srcadd"), btn(f"💡 Кандидаты ({fresh})", "cand")],
            [btn("📥 Выгрузить", "srcexp"), btn("📤 Загрузить", "srcadd")],
            [btn("‹ В пульт", *BACK)],
        ],
    )


@screen("srcadd", "sources")
async def ask_links(ctx: Ctx) -> Page:
    text = "Пришлите ссылку на группу или канал ВК, Telegram или MAX. Можно много ссылок сразу или файл выгрузки (.csv, .txt)."
    return await ctx.ask("srcadd", text, ("srcs",))


@reply("srcadd", "sources")
async def add_links(ctx: Ctx) -> Page | str:
    text = ctx.message.text or ctx.message.caption or ""
    if doc := ctx.message.document:
        if (doc.file_size or 0) > 500_000:
            return "Файл слишком большой."
        buf = await ctx.app.bot.download(doc)
        text = buf.read().decode("utf-8", "replace")
    rows_in = sources.read_csv(text)[:50]
    if not rows_in:
        return "Не вижу ссылок. Пример: https://t.me/имя_канала"
    await ctx.state.clear()
    if len(rows_in) > 1:
        await ctx.message.answer(f"Проверяю ссылок: {len(rows_in)}. Это займёт до минуты.")
    done = []
    for row in rows_in:
        result = await sources.add(ctx.app.db, ctx.app.registry, row["url"])
        if result.source_id and not result.existed:
            with ctx.app.db.session() as s:
                sources.apply_row(s, result.source_id, row)
                audit.record(s, ctx.user_id, "source.add", result.title)
        done.append(result)
    if len(done) == 1:
        one = done[0]
        if one.error:
            return f"Не получилось: {one.error}"
        ctx.id = one.source_id
        return await (source_card if one.existed else first_look)(ctx)
    lines = [
        f"⚠️ {e(d.link)}: {e(d.error)}" if d.error else f"{'♻️ уже есть' if d.existed else '✅'} {e(d.title)}"
        for d in done
    ]
    rows = [
        [btn(f"Настроить: {d.title}"[:60], "look", d.source_id)]
        for d in done
        if d.source_id and not d.existed
    ]
    return Page(
        "<b>Готово</b>\nНовые источники на паузе, пока вы их не включите.\n\n" + "\n".join(lines),
        [*rows, [btn("‹ К источникам", "srcs")]],
    )


@screen("look", "sources")
async def first_look(ctx: Ctx) -> Page | str:
    """Пять последних постов после фильтров и выбор темы."""
    try:
        items = await sources.sample(ctx.app.db, ctx.app.registry, ctx.id)
    except CollectError as err:
        return str(err)
    parts = []
    with ctx.app.db.session() as s:
        src = s.get(Source, ctx.id)
        for raw, d in items:
            title = "[текст скрыт]" if d.status == "forbidden" else compose(d.text or raw.text)[0]
            where = f" → {e(sources.topic_title(s, d.topic))}" if d.status in ("ok", "review") else ""
            why = f"\n   <i>{e('; '.join(d.reasons))[:160]}</i>" if d.reasons else ""
            parts.append(f"{STATUS[d.status]}{where}\n{e(title[:120])}{why}")
        head = f"<b>{e(src.title)}</b> ({PLATFORM_NAMES[src.platform]})\nМестный источник: {'да' if src.is_local else 'нет, беру только посты про округ'}"
    rows = [
        [btn("🔀 Бот сам выбирает тему", "srcon", ctx.id, "auto")],
        [btn("📌 Своя тема для источника", "srcon", ctx.id, "own")],
        [btn("🗂 В одну из готовых тем", "srctop", ctx.id)],
        [btn("⏸ Пока не включать", "src", ctx.id)],
    ]
    return Page(
        head
        + "\n\nПоследние посты после фильтров:\n\n"
        + ("\n\n".join(parts) or "Постов пока нет.")
        + "\n\n<b>Куда направлять посты?</b>",
        rows,
    )


@screen("srcon", "sources")
async def turn_on(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        src = s.get(Source, ctx.id)
        if src is None:
            return "Источник удалён."
        if ctx.arg == "own":
            if src.topic is None:
                src.topic = topics.create_own(s, src.title[:128])
        elif ctx.arg == "auto":
            src.topic = None
        s.flush()
        src.enabled, src.error_count, src.last_error, src.next_poll_at = True, 0, "", now()
        topic_id = src.topic_id
        audit.record(s, ctx.user_id, "source.edit", src.title)
    problem = await ensure_thread(ctx.app, topic_id) if topic_id else ""
    page = await source_card(ctx)
    page.toast = "Источник включён"
    if problem:
        page.text += f"\n\n⚠️ {e(problem)}"
    return page


@screen("srctop", "sources")
async def choose_topic(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        if ctx.arg:
            src, topic = (
                s.get(Source, ctx.id),
                next((t for t in topics.postable(s) if t.id == int(ctx.arg)), None),
            )
            if src is None or topic is None:
                return "Источник или тема удалены."
            src.topic = topic
            s.flush()
        else:
            rows = grid([btn(t.title, "srctop", ctx.id, t.id) for t in topics.postable(s)])
            return Page("Все посты источника пойдут в эту тему:", [*rows, [btn("‹ Назад", "src", ctx.id)]])
    ctx.arg = ""
    return await turn_on(ctx)


@screen("src", "sources")
async def source_card(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        x = s.get(Source, ctx.id)
        if x is None:
            return "Источник удалён."
        lines = [
            f"<b>{e(x.title)}</b> · {PLATFORM_NAMES[x.platform]}",
            "Состояние: " + ("▶️ работает" if x.enabled else "⏸ пауза"),
            f"Тема: {e(x.topic.title) if x.topic else 'бот выбирает сам'}",
            f"Режим: {({'': 'как у системы', 'review': 'через модератора', 'auto': 'автоматически'})[x.mode]}",
            f"Проверка каждые {x.interval_s // 60} мин{' (подбирается сама)' if x.auto_interval else ''}",
            f"Доверие: {['низкое', 'обычное', 'высокое'][x.trust]}",
            f"Стоп-слова: {e(', '.join(x.stop_words)) if x.stop_words else 'нет'}",
        ]
        if x.last_error:
            lines.append(f"⚠️ {e(x.last_error)}")
        i = x.id
        rows = [
            [
                btn("⏸ Пауза" if x.enabled else "▶️ Включить", "srcset", i, "enabled"),
                btn("👁 Последние посты", "look", i),
            ],
            [btn("🗂 Тема", "look", i), btn("⚙️ Режим", "srcset", i, "mode")],
            [
                btn(f"📷 Фото: {'да' if x.take_photos else 'нет'}", "srcset", i, "take_photos"),
                btn(f"📄 Текст: {'полный' if x.full_text else 'краткий'}", "srcset", i, "full_text"),
            ],
            [btn("⏱ Интервал", "srcint", i), btn("🤝 Доверие", "srcset", i, "trust")],
            [
                btn(f"📍 Местный: {'да' if x.is_local else 'нет'}", "srcset", i, "is_local"),
                btn("🚫 Стоп-слова", "srcstop", i),
            ],
            [
                btn(
                    f"🚨 Срочное в общую тему: {'да' if x.urgent_to_mixed else 'нет'}",
                    "srcset",
                    i,
                    "urgent_to_mixed",
                )
            ],
            [link("Открыть", x.url), btn("🌐 Прокси", "srcproxy", i), btn("🗑 Удалить", "srcdel", i)],
            [btn("‹ К источникам", "srcs")],
        ]
    return Page("\n".join(lines), rows)


@screen("srcset", "sources")
async def toggle(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        x = s.get(Source, ctx.id)
        if x is None:
            return "Источник удалён."
        if ctx.arg in ("enabled", "take_photos", "full_text", "is_local", "urgent_to_mixed"):
            setattr(x, ctx.arg, not getattr(x, ctx.arg))
            if ctx.arg == "enabled" and x.enabled:
                x.error_count, x.last_error, x.next_poll_at = 0, "", now()
        elif ctx.arg == "trust":
            x.trust = (x.trust + 1) % 3
        elif ctx.arg == "mode":
            x.mode = {"": "review", "review": "auto", "auto": ""}[x.mode]
        audit.record(s, ctx.user_id, "source.edit", x.title, field=ctx.arg)
    return await source_card(ctx)


@screen("srcint", "sources")
async def interval(ctx: Ctx) -> Page | str:
    if ctx.arg:
        with ctx.app.db.session() as s:
            x = s.get(Source, ctx.id)
            minutes = int(ctx.arg)
            if minutes and minutes not in INTERVALS:
                return "Такого интервала нет."
            x.auto_interval = minutes == 0
            if minutes:
                x.interval_s = minutes * 60
        return await source_card(ctx)
    rows = grid([btn(t, "srcint", ctx.id, m) for m, t in INTERVALS.items()], 3)
    return Page(
        "Как часто проверять источник?",
        [[btn("🤖 Подбирать самому", "srcint", ctx.id, 0)], *rows, [btn("‹ Назад", "src", ctx.id)]],
    )


@screen("srcstop", "sources")
async def ask_stop_words(ctx: Ctx) -> Page:
    return await ctx.ask(
        "srcstop",
        "Пришлите стоп-слова через запятую. <code>гараж*</code> ловит и «гаражный». Чтобы очистить, пришлите минус: -",
        ("src", ctx.id),
        id=ctx.id,
    )


@reply("srcstop", "sources")
async def save_stop_words(ctx: Ctx) -> Page | str:
    text = (ctx.message.text or "").strip()
    with ctx.app.db.session() as s:
        s.get(Source, ctx.id).stop_words = (
            [] if text == "-" else [w.strip()[:60] for w in text.split(",") if w.strip()][:100]
        )
    await ctx.state.clear()
    return await source_card(ctx)


@screen("srcproxy", "sources")
async def ask_proxy(ctx: Ctx) -> Page:
    return await ctx.ask(
        "srcproxy",
        "Пришлите адрес прокси: <code>http://…</code> или <code>socks5://…</code>. Чтобы убрать, пришлите минус: -",
        ("src", ctx.id),
        id=ctx.id,
    )


@reply("srcproxy", "sources")
async def save_proxy(ctx: Ctx) -> Page | str:
    text = (ctx.message.text or "").strip()
    if text != "-" and not text.startswith(("http://", "https://", "socks5://")):
        return "Адрес должен начинаться с http:// или socks5://"
    with ctx.app.db.session() as s:
        s.get(Source, ctx.id).proxy = "" if text == "-" else text
    await ctx.state.clear()
    return await source_card(ctx)


@screen("srcdel", "sources")
async def delete(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        x = s.get(Source, ctx.id)
        if x is None:
            return "Уже удалён."
        if ctx.arg != "yes":
            return Page(
                f"Удалить источник «{e(x.title)}»? Собранные посты останутся в поиске.",
                [[btn("🗑 Удалить", "srcdel", ctx.id, "yes")], [btn("‹ Назад", "src", ctx.id)]],
            )
        audit.record(s, ctx.user_id, "source.delete", x.title)
        s.delete(x)
    ctx.id = 0
    return await source_list(ctx)


@screen("srcexp", "sources")
async def export(ctx: Ctx) -> str:
    with ctx.app.db.session() as s:
        data = sources.export_csv(s)
    await ctx.app.bot.send_document(
        ctx.user_id,
        BufferedInputFile(data.encode("utf-8-sig"), "sources.csv"),
        caption="Список источников. Этот же файл можно загрузить обратно.",
    )
    return "Готово"


@screen("cand", "sources")
async def candidates(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        if ctx.id and ctx.arg == "hide":
            if c := s.get(Candidate, ctx.id):
                c.status = "hidden"
                s.flush()
        items = list(
            s.scalars(
                select(Candidate)
                .where(Candidate.status == "new")
                .order_by(Candidate.mentions.desc())
                .limit(8)
            )
        )
        lines = [f"{c.mentions}× {PLATFORM_NAMES[c.platform]} · {e(c.url)}" for c in items]
        rows = [
            [btn(f"➕ {c.ext_id}"[:40], "candadd", c.id), btn("Скрыть", "cand", c.id, "hide")] for c in items
        ]
    return Page(
        "<b>Кандидаты</b>\nНа эти сообщества ссылаются ваши источники.\n\n"
        + ("\n".join(lines) or "Пока никого."),
        [*rows, [btn("‹ К источникам", "srcs")]],
    )


@screen("candadd", "sources")
async def candidate_add(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        c = s.get(Candidate, ctx.id)
        if c is None:
            return "Кандидат уже убран."
        url = c.url
    result = await sources.add(ctx.app.db, ctx.app.registry, url)
    if result.error:
        return result.error
    ctx.id = result.source_id
    return await first_look(ctx)
