"""Модерация постов и журнал отсеянного."""

from sqlalchemy import func, select

from vestnik.bot.ui import Ctx, Page, btn, e, grid, link, reply, screen
from vestnik.config import TZ
from vestnik.db.models import Post, PostStatus
from vestnik.publisher.render import render
from vestnik.services import audit, decisions, settings, topics
from vestnik.services.intake import effective_mode

BACK = ("adm",)
REJECTED = (PostStatus.REJECTED, PostStatus.FORBIDDEN, PostStatus.DUPLICATE)


def _card(ctx: Ctx, s, post: Post) -> Page:
    total = s.scalar(select(func.count(Post.id)).where(Post.status.in_(decisions.OPEN)))
    head = [f"📝 <b>Пост №{post.id}</b> · в очереди решений: {total}"]
    head.append(
        f"Тема: {e(post.topic.title) if post.topic else 'не выбрана'} · уверенность {post.confidence}%"
    )
    if post.author_id:
        head.append(f"Автор: <code>{post.author_id}</code> (в группе не показываем)")
    if post.source_state != "ok":
        head.append("⚠️ Исходный пост " + ("удалён" if post.source_state == "deleted" else "изменён"))
    if post.reasons:
        head.append("Почему на проверке: " + e("; ".join(post.reasons))[:500])
    photos = sum(1 for m in post.media or [] if m.get("kind") == "photo")
    if photos:
        head.append(f"Фото: {photos}")
    html = render(post.title, post.body, topics.marks_for(s, post), with_media=bool(photos))
    if len(html) > 3000:
        html = render(post.title, post.body[:2000] + "…", topics.marks_for(s, post))
    rows = []
    if ctx.app.can(ctx.user_id, "posts.decide"):
        if effective_mode(s, post.source) != "dry_run":
            rows.append([btn("✅ Опубликовать", "mok", post.id)])
        rows.append([btn("🗂 Сменить тему", "mtop", post.id), btn("🚫 Это реклама", "mad", post.id)])
        rows.append([btn("✖️ Отклонить", "mno", post.id)])
    if ctx.app.can(ctx.user_id, "posts.edit"):
        rows.append([btn("✏️ Правка", "medit", post.id)])
    nav = [btn("Дальше ›", "mod", post.id)]
    if post.url.startswith("http"):
        nav.insert(0, link("Оригинал", post.url))
    rows += [nav, [btn("‹ В пульт", *BACK)]]
    note = (
        "\n<i>Режим «только показ»: опубликовать пока нельзя.</i>"
        if settings.get(s, "mode") == "dry_run"
        else ""
    )
    return Page("\n".join(head) + note + "\n\n———\n\n" + html, rows)


@screen("mod", "posts.view")
async def moderation(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        post = decisions.next_open(s, ctx.id)
        if post is None:
            return Page("Всё разобрано 👌", [[btn("‹ В пульт", *BACK)]])
        return _card(ctx, s, post)


async def _next(ctx: Ctx, toast: str) -> Page:
    page = await moderation(ctx)
    page.toast = toast
    return page


@screen("mok", "posts.decide")
async def approve(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        decisions.approve(s, ctx.id, ctx.user_id)
    ctx.app.wake.set()
    await _listing_changed(ctx, "active")
    return await _next(ctx, "Поставлено в очередь")


@screen("mno", "posts.decide")
async def reject(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        decisions.reject(s, ctx.id, ctx.user_id)
    await _listing_changed(ctx, "rejected")
    return await _next(ctx, "Отклонено")


@screen("mad", "posts.decide")
async def mark_ad(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        decisions.mark_ad(s, ctx.id, ctx.user_id)
    await _listing_changed(ctx, "rejected")
    return await _next(ctx, "Запомнил: это реклама")


async def _listing_changed(ctx: Ctx, status: str) -> None:
    """Автору объявления или новости говорим, что решили."""
    from vestnik.services import listings

    with ctx.app.db.session() as s:
        note = listings.on_decision(s, ctx.id, status)
    if note:
        await ctx.app.tell(note[0], note[1])


@screen("mtop", "posts.decide")
async def pick_topic(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        if ctx.arg:
            return _card(ctx, s, decisions.set_topic(s, ctx.id, int(ctx.arg), ctx.user_id))
        rows = grid([btn(t.title, "mtop", ctx.id, t.id) for t in topics.postable(s)])
    return Page("Куда отправить пост?", [*rows, [btn("‹ Назад", "mcard", ctx.id)]])


@screen("mcard", "posts.view")
async def card(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        post = s.get(Post, ctx.id)
        if post is None or post.status not in decisions.OPEN:
            return "Уже обработано."
        return _card(ctx, s, post)


@screen("medit", "posts.edit")
async def edit(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        post = s.get(Post, ctx.id)
        if post is None or post.status not in decisions.OPEN:
            return "Уже обработано."
        text = f"{post.title}\n{post.body}".strip()
    return await ctx.ask(
        "medit",
        f"Пришлите новый текст целиком. Первая строка станет заголовком.\n\n<code>{e(text[:3500])}</code>",
        ("mcard", ctx.id),
        id=ctx.id,
    )


@reply("medit", "posts.edit")
async def edited(ctx: Ctx) -> Page | str:
    text = (ctx.message.text or "").strip()
    if not text:
        return "Нужен текст."
    with ctx.app.db.session() as s:
        post = decisions.edit_text(s, ctx.id, text, ctx.user_id)
        page = _card(ctx, s, post)
    await ctx.state.clear()
    return page


# --- отсеянное ---


@screen("rej", "posts.view")
async def rejected(ctx: Ctx) -> Page:
    offset = max(ctx.id, 0)
    with ctx.app.db.session() as s:
        posts = list(
            s.scalars(
                select(Post).where(Post.status.in_(REJECTED)).order_by(Post.id.desc()).limit(6).offset(offset)
            )
        )
        lines, rows = [], []
        for p in posts:
            text = "[текст не хранится]" if p.status == PostStatus.FORBIDDEN else (p.title or p.raw_text)[:90]
            src = p.source.title if p.source else "житель"
            lines.append(
                f"№{p.id} · {p.created_at.astimezone(TZ):%d.%m %H:%M} · {e(src)}\n<b>{e(p.stage)}</b>: {e('; '.join(p.reasons or []))[:200]}\n{e(text)}\n"
            )
            if p.status != PostStatus.FORBIDDEN and ctx.app.can(ctx.user_id, "posts.decide"):
                rows.append(
                    [btn(f"↩️ Вернуть №{p.id}", "back", p.id, offset), btn(f"👁 №{p.id}", "rejv", p.id, offset)]
                )
    nav = []
    if offset:
        nav.append(btn("‹ Новее", "rej", max(offset - 6, 0)))
    if len(posts) == 6:
        nav.append(btn("Старее ›", "rej", offset + 6))
    return Page(
        "<b>Отсеянное</b>\n\n" + ("\n".join(lines) or "Пока пусто."), [*rows, nav, [btn("‹ В пульт", *BACK)]]
    )


@screen("rejv", "posts.view")
async def rejected_one(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        p = s.get(Post, ctx.id)
        if p is None or p.status not in REJECTED or p.status == PostStatus.FORBIDDEN:
            return "Пост недоступен."
        text = f"<b>№{p.id}: {e(p.stage)}</b>\n{e('; '.join(p.reasons or []))}\n\n{e(p.raw_text[:3000])}"
        rows = [[btn("↩️ Вернуть", "back", p.id, ctx.arg)]]
        if p.stage == "реклама":
            rows[0].append(btn("🙅 Это не реклама", "back", p.id, ctx.arg))
        if p.url.startswith("http"):
            rows.append([link("Оригинал", p.url)])
    return Page(text, [*rows, [btn("‹ Назад", "rej", int(ctx.arg or 0))]])


@screen("back", "posts.decide")
async def bring_back(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        decisions.bring_back(s, ctx.id, ctx.user_id)
    ctx.id = int(ctx.arg or 0)
    page = await rejected(ctx)
    page.toast = "Вернул на модерацию"
    return page


# --- «пост про меня — уберите» ---


@screen("fgo", "posts.decide")
async def forget(ctx: Ctx) -> str:
    from vestnik.publisher.sender import unpublish

    gone = await unpublish(ctx.app.bot, ctx.app.db, ctx.id, ctx.app.env.group_id)
    with ctx.app.db.session() as s:
        decisions.forget(s, ctx.id, ctx.user_id)
        if not gone:
            audit.record(s, 0, "post.forget", ctx.id, note="не удалён из группы")
    if ctx.arg:
        await ctx.app.tell(int(ctx.arg), "Пост убран." if gone else "Пост скоро уберут.")
    return (
        "Пост стёрт из базы и группы."
        if gone
        else "Из базы стёрт, но в группе удалите пост вручную: Telegram не дал это сделать боту."
    )
