"""Подмена Telegram: в сеть ничего не уходит, все вызовы записываются."""

from datetime import UTC, datetime
from itertools import count

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import TelegramMethod
from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, Update, User

from vestnik.app import make_app, make_dispatcher
from vestnik.collectors.registry import Registry
from vestnik.config import Env
from vestnik.services import settings

OWNER, MOD, USER = 1, 2, 50
GROUP = -1001234567890


class FakeSession(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls: list[TelegramMethod] = []
        self.errors: dict[str, list] = {}
        self.ids = count(1000)
        self.forum = True
        self.admins = [OWNER]

    def fail(self, method: str, *errors) -> None:
        """Следующие вызовы метода упадут по очереди; `None` — успех."""
        self.errors.setdefault(method, []).extend(errors)

    def of(self, *names: str) -> list:
        return [c for c in self.calls if type(c).__name__ in names]

    async def close(self) -> None: ...

    async def stream_content(self, *a, **kw):
        yield b""

    async def make_request(self, bot, method, timeout=None):  # noqa: ASYNC109
        name = type(method).__name__
        queue = self.errors.get(name)
        if queue and (err := queue.pop(0)):
            raise err(method=method) if isinstance(err, type) else err
        self.calls.append(method)
        chat = getattr(method, "chat_id", 0)

        def msg(i=None):
            return Message(
                message_id=i or next(self.ids),
                date=datetime.now(UTC),
                chat=Chat(id=chat, type="private" if chat > 0 else "supergroup"),
            )

        if name in ("SendMessage", "SendPhoto", "SendDocument"):
            return msg()
        if name == "SendMediaGroup":
            return [msg() for _ in method.media]
        if name in ("EditMessageText", "EditMessageCaption"):
            return msg(method.message_id)
        if name == "CreateForumTopic":
            from aiogram.types import ForumTopic

            return ForumTopic(message_thread_id=next(self.ids), name=method.name, icon_color=0)
        if name == "GetMe":
            return User(
                id=999,
                is_bot=True,
                first_name="Бот",
                username="vestnik_bot",
                can_read_all_group_messages=True,
            )
        if name == "GetFile":
            from aiogram.types import File

            return File(file_id=method.file_id, file_unique_id="x", file_path="x.jpg")
        if name == "GetChat":
            from aiogram.types import ChatFullInfo

            return ChatFullInfo.model_construct(
                id=chat,
                type="supergroup",
                title="Группа",
                is_forum=self.forum,
                username="ivan" if chat > 0 else None,
            )
        if name in ("GetChatMember", "GetChatAdministrators"):
            from aiogram.types import ChatMemberAdministrator

            def admin(uid):
                rights = {f: True for f in ChatMemberAdministrator.model_fields if f.startswith("can_")}
                return ChatMemberAdministrator.model_construct(
                    status="administrator",
                    user=User(id=uid, is_bot=False, first_name="A"),
                    is_anonymous=False,
                    **rights,
                )

            return admin(method.user_id) if name == "GetChatMember" else [admin(i) for i in self.admins]
        return True


class World:
    """Бот целиком: база, диспетчер и поддельный Telegram."""

    def __init__(self, tmp_path, http=None):
        self.tg = FakeSession()
        env = Env(_env_file=None, bot_token="1:x", owner_id=OWNER, group_id=GROUP, data_dir=tmp_path)
        self.app = make_app(env, Bot("999:" + "x" * 35, session=self.tg), Registry("key", http=http))
        self.dp = make_dispatcher(self.app)
        self.db = self.app.db
        self._ids = count(1)
        self.set(night_from=0, night_to=0)  # иначе после 23:00 по Новосибирску тесты ждали бы утра

    def set(self, **values):
        with self.db.session() as s:
            for k, v in values.items():
                settings.put(s, k, v)

    async def send(self, text=None, user=USER, chat=None, photo=None, **kw):
        """Сообщение от человека; `chat` — группа."""
        kind = (
            {"id": chat, "type": "supergroup", "is_forum": True} if chat else {"id": user, "type": "private"}
        )
        if photo:
            kw["photo"] = [PhotoSize(file_id=photo, file_unique_id=photo, width=9, height=9)]
            kw["caption"] = text
            text = None
        m = Message(
            message_id=next(self._ids),
            date=datetime.now(UTC),
            chat=Chat(**kind),
            from_user=User(id=user, is_bot=False, first_name=f"Ч{user}"),
            text=text,
            **kw,
        )
        await self.dp.feed_update(self.app.bot, Update(update_id=next(self._ids), message=m))
        return m

    async def press(self, data: str, user=USER, chat=None):
        kind = {"id": chat, "type": "supergroup"} if chat else {"id": user, "type": "private"}
        m = Message(message_id=next(self._ids), date=datetime.now(UTC), chat=Chat(**kind), text="…")
        q = CallbackQuery(
            id="1",
            from_user=User(id=user, is_bot=False, first_name=f"Ч{user}"),
            chat_instance="1",
            message=m,
            data=data,
        )
        await self.dp.feed_update(self.app.bot, Update(update_id=next(self._ids), callback_query=q))

    async def tap(self, label: str, user=USER):
        """Нажимает кнопку, которую человек видит на последнем экране."""
        for call in reversed(self.tg.calls):
            if getattr(call, "chat_id", None) == user and (markup := getattr(call, "reply_markup", None)):
                for row in markup.inline_keyboard:
                    for b in row:
                        if label in b.text and b.callback_data:
                            await self.press(b.callback_data, user)
                            return
                break
        raise AssertionError(f"нет кнопки «{label}» на экране: {self.screen(user)!r}")

    def screen(self, user=USER) -> str:
        for call in reversed(self.tg.calls):
            if getattr(call, "chat_id", None) == user and getattr(call, "text", None):
                return call.text
        return ""

    def toast(self) -> str:
        calls = self.tg.of("AnswerCallbackQuery")
        return (calls[-1].text or "") if calls else ""

    def buttons(self, user=USER) -> list[str]:
        for call in reversed(self.tg.calls):
            if getattr(call, "chat_id", None) == user and (markup := getattr(call, "reply_markup", None)):
                return [b.text for row in markup.inline_keyboard for b in row]
        return []

    def in_group(self) -> list:
        return [c for c in self.tg.of("SendMessage", "SendPhoto", "SendMediaGroup") if c.chat_id == GROUP]
