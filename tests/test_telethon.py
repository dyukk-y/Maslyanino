"""Чтение через отдельный аккаунт. Модуль необязательный: без него тесты пропускаются."""

from datetime import UTC, datetime

import pytest

from vestnik.collectors.base import AccessDenied, RateLimited

telethon = pytest.importorskip("telethon")


class FakeAccount:
    def __init__(self, messages=(), error=None, entity=None):
        self.messages, self.error, self.entity = list(messages), error, entity

    def is_connected(self):
        return True

    async def get_entity(self, name):
        if self.error:
            raise self.error
        return self.entity

    async def get_messages(self, name, limit=None, min_id=0, reverse=False, ids=None):
        if self.error:
            raise self.error
        if ids is not None:
            return next((m for m in self.messages if m.id == ids), None)
        found = sorted((m for m in self.messages if m.id > min_id), key=lambda m: m.id, reverse=not reverse)
        return found[:limit]


def tl(i, text="", **kw):
    from telethon.tl.types import Message, PeerChannel

    return Message(id=i, peer_id=PeerChannel(1), date=datetime(2026, 12, 30, tzinfo=UTC), message=text, **kw)


def tl_photo():
    from telethon.tl.types import MessageMediaPhoto, Photo

    return MessageMediaPhoto(
        photo=Photo(id=1, access_hash=1, file_reference=b"", date=None, sizes=[], dc_id=1)
    )


async def test_telethon_joins_albums_and_keeps_cursor():
    from vestnik.collectors.telethon_reader import TelethonCollector

    album = [tl(11, "Подпись", grouped_id=5, media=tl_photo()), tl(12, grouped_id=5, media=tl_photo())]
    reader = TelethonCollector(FakeAccount([tl(10, "Старое"), *album, tl(13, "Новое")]))
    posts = await reader.fetch_new("gruppa", "10")
    assert [(p.ext_id, p.text, len(p.media)) for p in posts] == [("11", "Подпись", 2), ("13", "Новое", 0)]
    assert posts[0].url == "https://t.me/gruppa/11" and posts[0].media[1].url == "telethon:gruppa/12"
    assert await reader.fetch_one("gruppa", "99") is None


async def test_telethon_errors_are_explained():
    from telethon import errors
    from telethon.tl.types import User

    from vestnik.collectors.telethon_reader import TelethonCollector

    def reader(**kw):
        return TelethonCollector(FakeAccount(**kw))

    with pytest.raises(RateLimited) as wait:
        await reader(error=errors.FloodWaitError(None, 42)).fetch_new("x")
    assert wait.value.retry_after == 42
    with pytest.raises(AccessDenied, match="закрыта"):
        await reader(error=errors.ChannelPrivateError(None)).fetch_new("x")
    with pytest.raises(AccessDenied, match="telethon-login"):
        await reader(error=errors.AuthKeyUnregisteredError(None)).fetch_new("x")
    with pytest.raises(AccessDenied, match="личный"):
        await reader(entity=User(id=1)).check("x")
