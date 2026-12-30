"""MAX, второй способ: официальный Bot API. Отдаёт посты, только если бот — админ канала.

Список каналов API не выдаёт (GET /chats отключён в июне 2026), поэтому каналы узнаём из событий bot_added.
"""

from vestnik.collectors.base import (
    AccessDenied,
    CollectError,
    LayoutChanged,
    RawPost,
    SourceInfo,
    cursor_int,
)
from vestnik.collectors.http import Http
from vestnik.collectors.max import parse_message, stamp

API = "https://platform-api2.max.ru/"


def to_raw(message: dict, chat_id: str) -> RawPost:
    """В Bot API номер, текст и вложения лежат в `body`, остальное — рядом."""
    body = message.get("body")
    if not isinstance(body, dict) or not body.get("mid") or not message.get("timestamp"):
        raise LayoutChanged("MAX: в сообщении нет номера или времени")
    flat = {
        "id": body["mid"],
        "text": body.get("text"),
        "timestamp": message["timestamp"],
        "attachments": body.get("attachments"),
        "link": message.get("link"),
        "url": message.get("url"),
    }
    post = parse_message(flat, chat_id)
    post.ext_id = str(body["mid"])  # по нему же читаем пост заново
    post.url = message.get("url") or ""
    return post


class MaxBotCollector:
    """`ext_id` источника — числовой номер канала."""

    platform = "max"

    def __init__(self, http: Http, token: str):
        self.http, self.token = http, token

    async def _get(self, path: str, **params) -> dict | None:
        resp = await self.http.request(
            "GET", API + path, params=params, headers={"Authorization": self.token}
        )
        if resp.status_code == 404:
            return None
        try:
            data = resp.json()
        except ValueError as e:
            raise LayoutChanged("MAX: ответ Bot API не в формате JSON") from e
        if not isinstance(data, dict):
            raise LayoutChanged("MAX: неожиданный ответ Bot API")
        return data

    async def check(self, ext_id: str) -> SourceInfo:
        if not ext_id.lstrip("-").isdigit():
            raise AccessDenied("MAX: добавьте бота в канал админом, и канал появится в списке источников сам")
        chat = await self._get(f"chats/{ext_id}")
        if chat is None or chat.get("status") != "active":
            raise AccessDenied("MAX: бот не состоит в этом канале")
        if chat.get("type") != "channel":
            raise AccessDenied("MAX: это чат, а не канал")
        return SourceInfo("max", ext_id, chat.get("link") or "", chat.get("title") or ext_id, "botapi")

    async def fetch_new(self, ext_id: str, cursor: str = "", limit: int = 20) -> list[RawPost]:
        data = await self._get("messages", chat_id=ext_id, count=100 if cursor else limit)
        if data is None:
            raise AccessDenied("MAX: канал недоступен, проверьте, что бот остался админом")
        if not isinstance(data.get("messages"), list):
            raise LayoutChanged("MAX: в ответе нет списка сообщений")
        posts = sorted((to_raw(m, ext_id) for m in data["messages"]), key=stamp)
        fresh = [p for p in posts if stamp(p) > cursor_int(cursor)]
        return fresh if cursor else fresh[-limit:]

    async def fetch_one(self, ext_id: str, post_id: str) -> RawPost | None:
        data = await self._get(f"messages/{post_id}")
        return to_raw(data, ext_id) if data else None

    async def new_channels(self, marker: int = 0) -> tuple[list[str], int]:
        """Каналы, куда бота добавили после отметки `marker`, и новая отметка."""
        params = {"types": "bot_added", "limit": 100, "timeout": 0}
        data = await self._get("updates", **params, **({"marker": marker} if marker else {}))
        if data is None:
            raise CollectError("MAX: события недоступны")
        found = [
            str(u["chat_id"])
            for u in data.get("updates") or []
            if u.get("update_type") == "bot_added" and u.get("is_channel") and u.get("chat_id")
        ]
        return list(dict.fromkeys(found)), data.get("marker") or marker
