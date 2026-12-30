"""Telegram через отдельный аккаунт (Telethon): открытые группы и каналы без веб-просмотра.

Необязателен и выключен по умолчанию: аккаунт могут заблокировать. Читает только открытое — то, у чего есть
публичное имя. Сам никуда не вступает и по приглашениям не ходит. Имена авторов сообщений не сохраняет.
"""

from pathlib import Path

from telethon import TelegramClient, errors, types

from vestnik.collectors.base import (
    AccessDenied,
    CollectError,
    Media,
    RateLimited,
    RawPost,
    SourceInfo,
    cursor_int,
)

PREFIX = "telethon:"


def make_client(session: Path, api_id: int, api_hash: str) -> TelegramClient:
    return TelegramClient(str(session), api_id, api_hash, flood_sleep_threshold=0)


def to_raw(group: list, name: str) -> RawPost:
    """Одно сообщение или альбом, собранный из нескольких."""
    first = min(group, key=lambda m: m.id)
    texts = [m for m in sorted(group, key=lambda m: m.id) if m.message]
    media = []
    for m in sorted(group, key=lambda m: m.id):
        if m.photo:
            media.append(Media("photo", f"{PREFIX}{name}/{m.id}"))
        elif m.video:
            media.append(Media("video"))
        elif m.poll:
            media.append(Media("poll"))
        elif m.document:
            media.append(Media("doc"))
    return RawPost(
        platform="tg",
        source_ext_id=name,
        ext_id=str(first.id),
        url=f"https://t.me/{name}/{first.id}",
        published_at=first.date,
        edited_at=first.edit_date if first.edit_date and not first.edit_hide else None,
        text="\n".join(m.message for m in texts),
        links=[
            x.url
            for m in texts
            for x in m.entities or []
            if isinstance(x, types.MessageEntityTextUrl) and x.url
        ],
        media=media,
        is_repost=first.fwd_from is not None,
        is_pinned=bool(first.pinned),
    )


def join_albums(messages: list, name: str) -> list[RawPost]:
    groups: dict[object, list] = {}
    for m in messages:
        if isinstance(m, types.Message):  # служебные сообщения не нужны
            groups.setdefault(m.grouped_id or f"id{m.id}", []).append(m)
    return sorted((to_raw(g, name) for g in groups.values()), key=lambda p: int(p.ext_id))


class TelethonCollector:
    platform = "tg"

    def __init__(self, client: TelegramClient):
        self.client = client

    async def _safe(self, call):
        try:
            if not self.client.is_connected():
                await self.client.connect()
            return await call()
        except errors.FloodWaitError as e:
            raise RateLimited(f"Telegram просит подождать {e.seconds} с", e.seconds) from e
        except (errors.UsernameInvalidError, errors.UsernameNotOccupiedError, ValueError) as e:
            raise AccessDenied("Telegram: группа или канал не найдены") from e
        except errors.ChannelPrivateError as e:
            raise AccessDenied("Telegram: группа закрыта, читать её нельзя") from e
        except errors.UnauthorizedError as e:
            raise AccessDenied(
                "Telegram: вход отдельного аккаунта слетел. Повторите: python -m vestnik telethon-login"
            ) from e
        except (errors.RPCError, OSError) as e:
            raise CollectError(f"Telegram (аккаунт): {type(e).__name__}") from e

    async def check(self, ext_id: str) -> SourceInfo:
        entity = await self._safe(lambda: self.client.get_entity(ext_id))
        if not isinstance(entity, types.Channel):
            raise AccessDenied("Telegram: это личный аккаунт или бот, а не группа и не канал")
        return SourceInfo("tg", ext_id, f"https://t.me/{ext_id}", entity.title, "telethon")

    async def fetch_new(self, ext_id: str, cursor: str = "", limit: int = 20) -> list[RawPost]:
        last = cursor_int(cursor)
        # с курсором идём от старых к новым: при большом потоке ничего не выпадет
        kw = {"min_id": last, "reverse": True, "limit": 100} if last else {"limit": limit}
        found = await self._safe(lambda: self.client.get_messages(ext_id, **kw))
        return join_albums(found, ext_id)

    async def fetch_one(self, ext_id: str, post_id: str) -> RawPost | None:
        found = await self._safe(lambda: self.client.get_messages(ext_id, ids=int(post_id)))
        return to_raw([found], ext_id) if isinstance(found, types.Message) else None

    async def download(self, url: str) -> bytes | None:
        name, _, number = url.removeprefix(PREFIX).partition("/")

        async def load():
            message = await self.client.get_messages(name, ids=int(number))
            return await self.client.download_media(message, file=bytes) if message else None

        return await self._safe(load)
