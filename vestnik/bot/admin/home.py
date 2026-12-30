"""Пульт: главный экран, сводка, режим, стоп-кран, настройки, роли, журнал, здоровье, копия, рассылка."""

import asyncio
from datetime import timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import FSInputFile, Message
from sqlalchemy import func, select

from vestnik.bot.context import App
from vestnik.bot.ui import Ctx, Page, btn, e, grid, reply, screen, show
from vestnik.config import TZ
from vestnik.db.models import (
    ActionLog,
    ChatMember,
    Post,
    PostStatus,
    Publication,
    PubState,
    Role,
    Source,
    User,
    now,
)
from vestnik.services import audit, backup, queue, roles, settings

router = Router(name="admin-home")
router.message.filter(F.chat.type == "private")
MODE_TITLES = {"dry_run": "👀 только показ", "review": "🧑‍⚖️ через модератора", "auto": "🤖 автоматически"}
BACK = ("adm",)


@router.message(Command("admin"))
async def cmd_admin(message: Message, app: App, state: FSMContext) -> None:
    await state.clear()
    page = await home(Ctx(app, message.from_user.id, state))
    if isinstance(page, Page):
        await show(message, page)
    else:
        await message.answer("Этот раздел только для команды «Вестника».")


@screen("adm")
async def home(ctx: Ctx) -> Page | str:
    app, uid = ctx.app, ctx.user_id
    with app.db.session() as s:
        role = roles.role_of(s, uid, app.owner)
        if role == Role.USER:
            return "Недостаточно прав."
        waiting = s.scalar(
            select(func.count(Post.id)).where(Post.status.in_((PostStatus.REVIEW, PostStatus.PREVIEW)))
        )
        queued = s.scalar(
            select(func.count(Publication.id)).where(
                Publication.state.in_((PubState.QUEUED, PubState.UNCERTAIN))
            )
        )
        mode, stopped = settings.get(s, "mode"), settings.get(s, "stopped")
    items = [
        ("posts.view", btn(f"📝 Модерация ({waiting})", "mod")),
        ("queue", btn(f"📤 Очередь ({queued})", "q")),
        ("sources", btn("📡 Источники", "srcs")),
        ("topics", btn("🗂 Темы", "tops")),
        ("posts.view", btn("🗑 Отсеянное", "rej")),
        ("ads", btn("💰 Заявки на рекламу", "ads")),
        ("chat.moderate", btn("🚨 Жалобы", "reps")),
        ("stats", btn("📊 Сводка", "sum")),
        ("mode", btn("⚙️ Режим", "mode")),
        ("settings", btn("🔧 Настройки", "sets")),
        ("roles", btn("👥 Роли", "roles")),
        ("directory.edit", btn("📒 Справочник", "dadm")),
        ("broadcast", btn("📣 Рассылка", "bc")),
        ("log", btn("📜 Журнал", "log")),
        ("stats", btn("🩺 Здоровье", "health")),
        ("backup", btn("💾 Копия базы", "bak")),
    ]
    rows = grid([b for perm, b in items if app.can(uid, perm)])
    if app.can(uid, "stop"):
        rows.insert(0, [btn("▶️ Снять стоп-кран" if stopped else "⛔️ СТОП-КРАН", "stop", 0 if stopped else 1)])
    head = "⛔️ <b>Публикации остановлены</b>\n" if stopped else ""
    return Page(
        f"{head}<b>Пульт «Вестника»</b>\nРежим: {MODE_TITLES[mode]}\nВаша роль: {roles.TITLES[role]}", rows
    )


@screen("stop", "stop")
async def stop(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        settings.put(s, "stopped", bool(ctx.id))
        audit.record(s, ctx.user_id, "stop.on" if ctx.id else "stop.off")
    page = await home(ctx)
    page.toast = "Публикации остановлены" if ctx.id else "Публикации снова идут"
    return page


@screen("mode", "mode")
async def mode(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        if ctx.arg == "guard":
            settings.put(s, "chat_guard", not settings.get(s, "chat_guard"))
            audit.record(s, ctx.user_id, "setting", "chat_guard")
        elif ctx.arg:
            settings.put(s, "mode", ctx.arg)
            audit.record(s, ctx.user_id, "mode", ctx.arg)
        current, guard = settings.get(s, "mode"), settings.get(s, "chat_guard")
    ctx.app.wake.set()
    rows = [[btn(("✅ " if m == current else "") + t, "mode", arg=m)] for m, t in MODE_TITLES.items()]
    rows.append([btn(f"🛡 Модерация чата: {'включена' if guard else 'выключена'}", "mode", arg="guard")])
    text = (
        "<b>Режим работы</b>\n\n👀 Только показ — в группу ничего не уходит, посты видны в разделе «Модерация».\n"
        "🧑‍⚖️ Через модератора — выходит только то, что вы одобрили.\n🤖 Автоматически — чистые посты выходят сами, спорные ждут вас.\n\n"
        "Пока включён «только показ», режимы отдельных источников не действуют.\n\n"
        "🛡 Модерация чата: проверка новичков, антиспам, антифлуд, предупреждения. Жалобы /report работают всегда."
    )
    return Page(text, [*rows, [btn("‹ Назад", *BACK)]])


@screen("sum", "stats")
async def summary(ctx: Ctx) -> Page:
    days = ctx.id or 1
    since = now() - timedelta(days=days)
    with ctx.app.db.session() as s:
        by_status = dict(
            s.execute(
                select(Post.status, func.count()).where(Post.created_at >= since).group_by(Post.status)
            ).all()
        )
        stages = s.execute(
            select(Post.stage, func.count())
            .where(
                Post.created_at >= since,
                Post.status.in_((PostStatus.REJECTED, PostStatus.FORBIDDEN, PostStatus.DUPLICATE)),
            )
            .group_by(Post.stage)
            .order_by(func.count().desc())
        ).all()
        sent = s.scalar(select(func.count(Publication.id)).where(Publication.sent_at >= since))
        joined = s.scalar(select(func.count()).select_from(ChatMember).where(ChatMember.joined_at >= since))
        left = s.scalar(select(func.count()).select_from(ChatMember).where(ChatMember.left_at >= since))
        broken = s.scalar(select(func.count(Source.id)).where(Source.last_error != ""))
        waiting = s.scalar(select(func.count(Post.id)).where(Post.status == PostStatus.REVIEW))
    lines = [
        f"<b>Сводка за {'сутки' if days == 1 else f'{days} дн.'}</b>",
        f"Собрано: {sum(by_status.values())}",
        f"Опубликовано: {sent}",
        f"Ждёт решения: {waiting}",
        f"В архив для поиска: {by_status.get(PostStatus.ARCHIVED, 0)}",
        "Отсеяно: " + (", ".join(f"{e(st or 'прочее')} {n}" for st, n in stages) or "0"),
        f"Источников с ошибками: {broken}",
        f"Группа: +{joined} / −{left}",
    ]
    rows = [
        [btn("Сутки", "sum", 1), btn("7 дней", "sum", 7), btn("30 дней", "sum", 30)],
        [btn("‹ Назад", *BACK)],
    ]
    return Page("\n".join(lines), rows)


# --- настройки ---

EDITABLE = {
    "post_interval_min": "Пауза между постами, минут",
    "night_from": "Ночь начинается в, часов",
    "night_to": "Ночь заканчивается в, часов",
    "first_import_limit": "Свежих постов при подключении источника",
    "fresh_hours": "Не публиковать старше, часов",
    "ad_reject_score": "Реклама: отсеивать с, баллов",
    "ad_review_score": "Реклама: на проверку с, баллов",
    "topic_min_confidence": "Тема: на проверку ниже, %",
    "listing_days": "Срок объявления, дней",
    "ad_terms": "Условия и прайс рекламы",
    "ad_remind_hours": "Напоминать о заявке через, часов",
    "welcome_text": "Приветствие новичка",
    "rules_text": "Правила группы",
    "newcomer_hours": "Ограничения новичка, часов",
    "flood_messages": "Флуд: сообщений",
    "flood_seconds": "Флуд: за секунд",
    "warns_to_mute": "Предупреждений до мута",
    "warns_to_ban": "Предупреждений до бана",
    "mute_hours": "Мут, часов",
    "warn_days": "Предупреждение сгорает через, дней",
    "raid_joins": "Массовый заход: человек",
    "raid_seconds": "Массовый заход: за секунд",
    "llm_daily_limit_rub": "Языковая модель: лимит в день, ₽",
    "llm_rub_per_usd": "Языковая модель: рублей за доллар",
}
KEYS = list(EDITABLE)


@screen("sets", "settings")
async def sets(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        values = settings.all_values(s)
    rows = []
    for i, (key, title) in enumerate(EDITABLE.items()):
        value = values[key]
        rows.append([btn(f"{title}: {value}" if isinstance(value, int) else f"✏️ {title}", "set", i)])
    return Page("<b>Настройки</b>\nНажмите, чтобы изменить.", [*rows, [btn("‹ Назад", *BACK)]])


@screen("set", "settings")
async def set_one(ctx: Ctx) -> Page | str:
    if not 0 <= ctx.id < len(KEYS):
        return "Такой настройки нет."
    key = KEYS[ctx.id]
    with ctx.app.db.session() as s:
        value = settings.get(s, key)
    return await ctx.ask(
        "set", f"<b>{EDITABLE[key]}</b>\nСейчас: {e(value)}\n\nПришлите новое значение.", ("sets",), id=ctx.id
    )


@reply("set", "settings")
async def set_value(ctx: Ctx) -> Page | str:
    key, text = KEYS[ctx.id], (ctx.message.text or "").strip()
    is_number = isinstance(settings.DEFAULTS[key], int)
    if not text or (is_number and not text.isdigit()):
        return "Нужно целое число, например 10." if is_number else "Пришлите текст."
    try:
        with ctx.app.db.session() as s:
            settings.put(s, key, int(text) if is_number else text[:2000])
            audit.record(s, ctx.user_id, "setting", key)
    except ValueError as err:
        return str(err)
    await ctx.state.clear()
    return await sets(ctx)


# --- роли ---


@screen("roles", "roles")
async def roles_list(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        people = list(s.scalars(select(User).where(User.role != Role.USER).order_by(User.role)))
    rows = [
        [btn(f"{roles.TITLES.get(u.role, u.role)}: {u.name or u.id}", "role", u.id)]
        for u in people
        if u.id != ctx.app.owner
    ]
    text = "<b>Команда</b>\n\nадмин — всё, кроме ролей, режима и копии базы\nмодератор — решения по постам и чату\nредактор — правка текстов и справочника"
    return Page(text, [*rows, [btn("➕ Добавить", "roleadd")], [btn("‹ Назад", *BACK)]])


@screen("roleadd", "roles")
async def role_add(ctx: Ctx) -> Page:
    return await ctx.ask(
        "roleadd", "Пришлите числовой ID человека. Он узнает его командой /id в личке с ботом.", ("roles",)
    )


@reply("roleadd", "roles")
async def role_who(ctx: Ctx) -> Page | str:
    text = (ctx.message.text or "").strip()
    if not text.isdigit() or len(text) > 15:
        return "Нужен числовой ID, например 123456789."
    await ctx.state.clear()
    ctx.id = int(text)
    return await role_one(ctx)


@screen("role", "roles")
async def role_one(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        if ctx.arg:
            try:
                roles.set_role(s, ctx.user_id, ctx.app.owner, ctx.id, ctx.arg)
            except ValueError as err:
                return str(err)
            audit.record(s, ctx.user_id, "role", ctx.id, role=ctx.arg)
        current = roles.role_of(s, ctx.id, ctx.app.owner)
    if ctx.arg:
        ctx.arg = ""
        return await roles_list(ctx)
    options = [Role.ADMIN, Role.MODERATOR, Role.EDITOR, Role.USER]
    rows = [[btn(("✅ " if r == current else "") + roles.TITLES[r], "role", ctx.id, r)] for r in options]
    return Page(f"Роль для <code>{ctx.id}</code>", [*rows, [btn("‹ Назад", "roles")]])


# --- журнал действий ---

ACTIONS = {
    "post.approve": "одобрил пост",
    "post.reject": "отклонил пост",
    "post.ad": "отметил рекламу, пост",
    "post.return": "вернул пост",
    "post.topic": "сменил тему поста",
    "post.edit": "исправил пост",
    "post.sent": "опубликован пост",
    "post.forget": "стёр пост",
    "stop.on": "включил стоп-кран",
    "stop.off": "снял стоп-кран",
    "mode": "сменил режим на",
    "setting": "изменил настройку",
    "role": "сменил роль",
    "source.add": "добавил источник",
    "source.edit": "изменил источник",
    "source.delete": "удалил источник",
    "topic.edit": "изменил тему",
    "broadcast": "сделал рассылку",
    "chat.warn": "предупредил",
    "chat.mute": "заглушил",
    "chat.ban": "забанил",
    "chat.delete": "удалил сообщение",
    "chat.undo": "отменил наказание",
    "ad.status": "заявка на рекламу",
}


@screen("log", "log")
async def log_page(ctx: Ctx) -> Page:
    offset = max(ctx.id, 0)
    with ctx.app.db.session() as s:
        items = audit.recent(s, 12, offset)
    lines = []
    for a in items:
        who = "бот" if a.actor_id == 0 else str(a.actor_id)
        mark = " (отменено)" if a.undone else ""
        lines.append(
            f"{a.at.astimezone(TZ):%d.%m %H:%M} · {who} · {ACTIONS.get(a.action, a.action)} {e(a.target)}{mark}"
        )
    rows = [
        [btn(f"↩️ Отменить: {ACTIONS.get(a.action, a.action)} {a.target}", "undo", a.id)]
        for a in items
        if a.action in ("chat.warn", "chat.mute", "chat.ban") and not a.undone
    ]
    nav = []
    if offset:
        nav.append(btn("‹ Новее", "log", max(offset - 12, 0)))
    if len(items) == 12:
        nav.append(btn("Старее ›", "log", offset + 12))
    return Page(
        "<b>Журнал действий</b>\n\n" + ("\n".join(lines) or "Пока пусто."),
        [*rows, nav, [btn("‹ Назад", *BACK)]],
    )


# --- здоровье и копия ---


@screen("health", "stats")
async def health(ctx: Ctx) -> Page:
    from vestnik.services.doctor import run_checks

    checks = await run_checks(ctx.app)
    lines = [f"{'✅' if c.ok else '⚠️' if c.soft else '❌'} {e(c.text)}" for c in checks]
    return Page(
        "<b>Здоровье системы</b>\n\n" + "\n".join(lines)[:3800],
        [[btn("🔄 Проверить ещё раз", "health")], [btn("‹ Назад", *BACK)]],
    )


@screen("bak", "backup")
async def make_backup(ctx: Ctx) -> str:
    path = await asyncio.to_thread(backup.make, ctx.app.env)
    await ctx.app.bot.send_document(
        ctx.user_id, FSInputFile(path), caption="Копия базы. Внутри данные жителей: никому не пересылайте."
    )
    return "Копия готова"


# --- рассылка ---


@screen("bc", "broadcast")
async def broadcast(ctx: Ctx) -> Page:
    return await ctx.ask(
        "bc",
        "Пришлите текст рассылки. Её получат все, кто писал боту. Перед отправкой покажу предпросмотр.",
        BACK,
    )


@reply("bc", "broadcast")
async def broadcast_preview(ctx: Ctx) -> Page | str:
    text = (ctx.message.text or "").strip()
    if not text or len(text) > 3500:
        return "Нужен текст до 3500 знаков."
    with ctx.app.db.session() as s:
        total = s.scalar(select(func.count(User.id)).where(User.blocked.is_(False)))
    await ctx.state.set_data({"handler": "bc", "text": text})
    return Page(
        f"<b>Предпросмотр. Получат: {total}</b>\n\n{e(text)}",
        [[btn("📣 Отправить всем", "bcgo")], [btn("✖️ Отмена", *BACK)]],
    )


@screen("bcgo", "broadcast")
async def broadcast_go(ctx: Ctx) -> Page | str:
    text = ctx.data.get("text")
    if not text:
        return "Рассылка уже отправлена или устарела."
    with ctx.app.db.session() as s:
        ids = list(s.scalars(select(User.id).where(User.blocked.is_(False))))
        audit.record(s, ctx.user_id, "broadcast", len(ids))

    async def deliver() -> None:
        done = 0
        for uid in ids:
            done += await ctx.app.tell(uid, e(text))
            await asyncio.sleep(0.05)  # Telegram разрешает около 30 сообщений в секунду
        await ctx.app.tell(ctx.user_id, f"Рассылка закончена: доставлено {done} из {len(ids)}.")

    ctx.app.spawn(deliver())
    return Page("Рассылка пошла. Напишу, когда закончу.", [[btn("‹ В пульт", *BACK)]])


# --- очередь ---


@screen("q", "queue")
async def queue_page(ctx: Ctx) -> Page:
    with ctx.app.db.session() as s:
        waiting = [
            (p.id, p.post.title, p.post.topic.title if p.post.topic else "—", p.post.urgent)
            for p in queue.pending(s, 10)
        ]
        unsure = [
            (p.id, p.post.title, p.error)
            for p in s.scalars(select(Publication).where(Publication.state == PubState.UNCERTAIN).limit(5))
        ]
    lines, rows = [], []
    for i, title, err in unsure:
        lines.append(f"❔ {e(title[:60])} — {e(err)}")
        rows.append([btn("✅ Вышел", "qun", i, "1"), btn("🔁 Не вышел, отправить", "qun", i, "0")])
    for n, (i, title, topic, urgent) in enumerate(waiting, 1):
        lines.append(f"{n}. {'🚨 ' if urgent else ''}{e(title[:60])} → {e(topic)}")
        rows.append([btn(f"{n} ⬆️ первым", "qtop", i), btn(f"{n} ✖️ снять", "qdel", i)])
    return Page(
        "<b>Очередь</b>\n\n" + ("\n".join(lines) or "Пусто."),
        [*rows, [btn("🔄 Обновить", "q")], [btn("‹ Назад", *BACK)]],
    )


@screen("qtop", "queue")
async def queue_top(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        if not queue.move_first(s, ctx.id):
            return "Пост уже ушёл из очереди."
    return await queue_page(ctx)


@screen("qdel", "queue")
async def queue_del(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        if not queue.cancel(s, ctx.id):
            return "Пост уже ушёл из очереди."
    return await queue_page(ctx)


@screen("qun", "queue")
async def queue_uncertain(ctx: Ctx) -> Page | str:
    with ctx.app.db.session() as s:
        if not queue.resolve_uncertain(s, ctx.id, ctx.arg == "1"):
            return "Уже решено."
    return await queue_page(ctx)


@screen("undo", "chat.moderate")
async def undo(ctx: Ctx) -> Page | str:
    from vestnik.bot.moderation.punish import undo_action

    with ctx.app.db.session() as s:
        exists = s.get(ActionLog, ctx.id) is not None
    if not exists or not await undo_action(ctx.app, ctx.id, ctx.user_id):
        return "Уже отменено или отменить нельзя."
    if ctx.app.can(ctx.user_id, "log"):
        ctx.id = 0
        page = await log_page(ctx)
        page.toast = "Отменено"
        return page
    return "Отменено"
