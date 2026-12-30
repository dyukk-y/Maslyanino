"""Проверка настройки: что не так и что сделать. Пишет по-русски."""

import shutil
from dataclasses import dataclass

from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramUnauthorizedError
from sqlalchemy import select, text

from vestnik.collectors.base import PLATFORM_NAMES, CollectError
from vestnik.db.models import Source, Topic
from vestnik.services import settings


@dataclass(slots=True)
class Check:
    ok: bool
    text: str
    soft: bool = False  # не мешает работе


async def run_checks(app, deep: bool = False) -> list[Check]:
    """`deep` — ещё и сходить в каждый источник."""
    out = [_database(app), _disk(app)]
    if not app.env.owner_id:
        out.append(Check(False, "OWNER_ID пустой. Напишите боту /id и впишите число в .env."))
    out += await _telegram(app)
    if not app.env.vk_service_key.get_secret_value():
        out.append(Check(False, "VK_SERVICE_KEY пустой: группы ВК читаться не будут.", soft=True))
    out += await _sources(app, deep)
    return out


def _database(app) -> Check:
    try:
        with app.db.session() as s:
            result = s.scalar(text("PRAGMA quick_check"))
    except Exception as e:
        return Check(
            False, f"База не открывается: {type(e).__name__}. Восстановите копию из папки data/backups."
        )
    return Check(
        result == "ok",
        "База в порядке." if result == "ok" else "База повреждена. Восстановите копию из папки data/backups.",
    )


def _disk(app) -> Check:
    free = shutil.disk_usage(app.env.data_dir).free // 2**20
    return Check(free > 200, f"Свободно на диске: {free} МБ." + ("" if free > 200 else " Освободите место."))


async def _telegram(app) -> list[Check]:
    if app.bot is None:
        return [Check(False, "BOT_TOKEN пустой или неверный. Возьмите токен у @BotFather и впишите в .env.")]
    try:
        me = await app.bot.get_me()
    except TelegramUnauthorizedError:
        return [Check(False, "Telegram не принял BOT_TOKEN. Скопируйте токен из @BotFather ещё раз.")]
    except TelegramNetworkError:
        return [
            Check(
                False,
                "Нет связи с Telegram. Если сервер в России, задайте TELEGRAM_PROXY или TELEGRAM_API_BASE в .env.",
            )
        ]
    out = [Check(True, f"Бот @{me.username} на связи.")]
    if me.can_read_all_group_messages is False:
        out.append(
            Check(
                False,
                "Боту видны не все сообщения группы. @BotFather → /setprivacy → Disable, затем заново добавьте бота в группу.",
                soft=True,
            )
        )
    with app.db.session() as s:
        group = settings.get(s, "group_id") or app.env.group_id
        lost = [t.title for t in s.scalars(select(Topic).where(Topic.thread_id.is_(None), Topic.postable))]
        any_topics = s.scalar(select(Topic.id).limit(1))
        mode, stopped = settings.get(s, "mode"), settings.get(s, "stopped")
    if not group:
        return [
            *out,
            Check(False, "Группа не привязана. Добавьте бота в группу админом и отправьте там /setup."),
        ]
    try:
        chat = await app.bot.get_chat(group)
    except TelegramAPIError as e:
        return [
            *out,
            Check(False, f"Группа {group} недоступна: {e}. Проверьте GROUP_ID и что бот добавлен в группу."),
        ]
    out.append(
        Check(
            bool(chat.is_forum),
            f"Группа «{chat.title}»: "
            + ("темы включены." if chat.is_forum else "темы выключены. Настройки группы → Темы → Включить."),
        )
    )
    from vestnik.bot.admin.topics import missing_rights

    lacking = await missing_rights(app.bot, group)
    out.append(
        Check(
            not lacking,
            "Права бота в порядке." if not lacking else "Не хватает прав: " + ", ".join(lacking) + ".",
        )
    )
    if not any_topics or lost:
        out.append(
            Check(False, "Не созданы темы: " + (", ".join(lost) or "все") + ". Отправьте /setup в группе.")
        )
    names = {
        "dry_run": "только показ, в группу ничего не уходит",
        "review": "через модератора",
        "auto": "автоматически",
    }
    out.append(Check(True, f"Режим: {names[mode]}." + (" Включён стоп-кран." if stopped else "")))
    return out


async def _sources(app, deep: bool) -> list[Check]:
    with app.db.session() as s:
        rows = [
            (x.platform, x.method, x.ext_id, x.proxy, x.title, x.enabled, x.last_error)
            for x in s.scalars(select(Source))
        ]
    if not rows:
        return [Check(False, "Источников нет. Пришлите боту ссылку на группу или канал.", soft=True)]
    out = []
    for platform, method, ext_id, proxy, title, enabled, error in rows:
        if deep and method != "bot":
            try:
                await app.registry.get(platform, method, proxy).fetch_new(ext_id, "", 1)
                error = ""
            except CollectError as e:
                error = str(e)
        if error:
            out.append(Check(False, f"{PLATFORM_NAMES[platform]} · {title}: {error}"))
        elif not enabled:
            out.append(Check(True, f"{PLATFORM_NAMES[platform]} · {title}: на паузе."))
    good = sum(1 for c in out if c.ok)
    out.append(Check(True, f"Источников без ошибок: {len(rows) - len(out) + good} из {len(rows)}."))
    return out
