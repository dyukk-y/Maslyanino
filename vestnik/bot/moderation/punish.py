"""Наказания и их отмена. Админов и команду бота не трогаем никогда."""

import logging
import time

from aiogram.exceptions import TelegramAPIError
from aiogram.types import ChatPermissions
from sqlalchemy import select, update

from vestnik.bot.context import App
from vestnik.db.models import ActionLog, Penalty, Role
from vestnik.services import audit, chatguard, roles

log = logging.getLogger(__name__)
MUTED = ChatPermissions(can_send_messages=False)
FREE = ChatPermissions(
    can_send_messages=True,
    can_send_audios=True,
    can_send_documents=True,
    can_send_photos=True,
    can_send_videos=True,
    can_send_video_notes=True,
    can_send_voice_notes=True,
    can_send_polls=True,
    can_send_other_messages=True,
    can_add_web_page_previews=True,
    can_invite_users=True,
)
_admins: dict[int, tuple[float, set[int]]] = {}
ADMINS_TTL = 300


async def is_untouchable(app: App, chat_id: int, user_id: int) -> bool:
    with app.db.session() as s:
        if roles.role_of(s, user_id, app.owner) != Role.USER:
            return True
    at, ids = _admins.get(chat_id, (0.0, set()))
    if time.monotonic() - at > ADMINS_TTL or not ids:
        try:
            ids = {m.user.id for m in await app.bot.get_chat_administrators(chat_id)}
        except TelegramAPIError as e:
            log.warning("список админов не получен: %s", e)
            return True  # не уверены — не трогаем
        _admins[chat_id] = (time.monotonic(), ids)
    return user_id in ids


async def punish(app: App, chat_id: int, user_id: int, reason: str, by: int = 0) -> str:
    """Следующая ступень лестницы. Возвращает текст для человека или пустую строку."""
    if await is_untouchable(app, chat_id, user_id):
        return ""
    with app.db.session() as s:
        p = chatguard.next_step(s, user_id, reason)
        kind, until, pid = p.kind, p.until, p.id
        warns = chatguard.active_warnings(s, user_id)
    try:
        if kind == "mute":
            await app.bot.restrict_chat_member(chat_id, user_id, MUTED, until_date=until)
        elif kind == "ban":
            await app.bot.ban_chat_member(chat_id, user_id)
    except TelegramAPIError as e:
        await app.alert(
            f"Наказание не сработало: {e}. Проверьте право бота «блокировка участников».", "chat.moderate"
        )
        with app.db.session() as s:
            s.get(Penalty, pid).revoked = True
        return ""
    with app.db.session() as s:
        audit.record(s, by, f"chat.{kind}", user_id, reason=reason, chat=chat_id, penalty=pid)
    return {"warn": f"предупреждение №{warns}", "mute": "временный запрет писать", "ban": "бан"}[kind]


async def undo_action(app: App, action_id: int, by: int) -> bool:
    """Одна кнопка: снимает наказание и само предупреждение. Повторное нажатие ничего не делает."""
    with app.db.session() as s:
        row = s.get(ActionLog, action_id)
        if row is None or row.action not in ("chat.warn", "chat.mute", "chat.ban"):
            return False
        done = s.execute(
            update(ActionLog)
            .where(ActionLog.id == action_id, ActionLog.undone.is_(False))
            .values(undone=True)
        )
        if done.rowcount != 1:
            return False
        kind, user_id, chat = row.action[5:], int(row.target), row.data["chat"]
        s.get(Penalty, row.data["penalty"]).revoked = True
        if kind != "warn":  # вместе с мутом и баном было записано нарушение
            last = s.scalar(
                select(Penalty)
                .where(Penalty.user_id == user_id, Penalty.kind == "warn", Penalty.revoked.is_(False))
                .order_by(Penalty.id.desc())
                .limit(1)
            )
            if last:
                last.revoked = True
        audit.record(s, by, "chat.undo", user_id)
    try:
        if kind == "mute":
            await app.bot.restrict_chat_member(chat, user_id, FREE)
        elif kind == "ban":
            await app.bot.unban_chat_member(chat, user_id, only_if_banned=True)
    except TelegramAPIError as e:
        log.warning("отмена не дошла до Telegram: %s", e)
        with app.db.session() as s:
            s.get(ActionLog, action_id).undone = False
            s.get(Penalty, s.get(ActionLog, action_id).data["penalty"]).revoked = False
        return False
    return True
