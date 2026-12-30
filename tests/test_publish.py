"""Отправка в группу: один раз, с пометкой, с честной реакцией на сбои."""

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.methods import SendMessage
from fake_tg import GROUP, OWNER, USER
from helpers import raw, setup

from vestnik.app import poll_source, publish_once
from vestnik.collectors.base import CollectError, Media
from vestnik.db.models import Post, PostStatus, Publication, PubState, Topic, now
from vestnik.services import intake, queue, settings
from vestnik.services.topics import by_key

STORM = "Штормовое предупреждение: в Маслянинском округе ожидается усиление ветра до 25 м/с"
M = SendMessage(chat_id=1, text="x")


@pytest.fixture
def feed(world):
    sid = setup(world.db)

    async def go(text=STORM, **kw):
        media = kw.pop("media", None)
        post = raw(text, **kw)
        if media:
            post.media = media
        return (await intake.take(world.db, sid, [post], False))[0]

    go.source = sid
    return go


def pub(world):
    with world.db.session() as s:
        return s.query(Publication).one()


async def test_goes_out_once_to_right_topic_with_mark(world, feed):
    await feed()
    assert await publish_once(world.app)
    assert not await publish_once(world.app)
    [msg] = world.in_group()
    with world.db.session() as s:
        assert msg.message_thread_id == by_key(s, "urgent").thread_id
        assert s.query(Post).one().status == PostStatus.PUBLISHED
    assert "ВК · <a href=" in msg.text and msg.link_preview_options.is_disabled


async def test_retry_after_returns_to_queue(world, feed):
    await feed()
    world.tg.fail("SendMessage", TelegramRetryAfter(M, "flood", 7))
    assert not await publish_once(world.app)
    p = pub(world)
    assert p.state == PubState.QUEUED and 5 < (p.not_before - now()).total_seconds() < 9
    with world.db.session() as s:
        assert queue.next_to_send(s) is None


async def test_broken_connection_is_never_repeated(world, feed):
    await feed()
    world.tg.fail("SendMessage", TelegramNetworkError(M, "HTTP Client says - Request timeout error"))
    await publish_once(world.app)
    assert pub(world).state == PubState.UNCERTAIN
    assert not await publish_once(world.app)
    assert world.in_group() == []
    assert "Неясно" in world.screen(OWNER)


async def test_no_connection_means_not_sent(world, feed):
    await feed()
    world.tg.fail("SendMessage", TelegramNetworkError(M, "HTTP Client says - ClientConnectorError: x"))
    await publish_once(world.app)
    assert pub(world).state == PubState.QUEUED


async def test_deleted_topic_returns_post_to_moderator(world, feed):
    await feed()
    world.tg.fail("SendMessage", TelegramBadRequest(M, "Bad Request: message thread not found"))
    await publish_once(world.app)
    with world.db.session() as s:
        t = by_key(s, "urgent")
        assert t.thread_id is None and t.broken
        assert s.query(Post).one().status == PostStatus.REVIEW
    assert "/setup" in world.screen(OWNER)


@pytest.mark.parametrize(
    "err",
    [
        TelegramForbiddenError(M, "Forbidden: bot was kicked"),
        TelegramBadRequest(M, "Bad Request: not enough rights to send text messages to the chat"),
    ],
)
async def test_bot_without_rights_stops_everything(world, feed, err):
    await feed()
    world.tg.fail("SendMessage", err)
    await publish_once(world.app)
    with world.db.session() as s:
        assert settings.get(s, "stopped")
    assert pub(world).state == PubState.QUEUED
    assert "права" in world.screen(OWNER)


async def test_photo_and_album_with_mark(world, feed, monkeypatch):
    async def image(url, proxy=""):
        return b"img"

    monkeypatch.setattr(world.app, "fetch_image", image)
    await feed(media=[Media("photo", "https://x/1")])
    await publish_once(world.app)
    [one] = world.tg.of("SendPhoto")
    assert one.caption.endswith("</a></i>") and len(one.caption) < 1100
    text = (
        "Экстренное предупреждение: паводок в Маслянино. "
        + "Поднялся уровень воды в реке Бердь, жителей просят быть внимательнее. " * 40
    )
    await feed(text, media=[Media("photo", f"https://x/{i}") for i in range(3)])
    await publish_once(world.app)
    [album] = world.tg.of("SendMediaGroup")
    assert album.media[0].caption.endswith("</a></i>") and album.media[1].caption is None


async def test_bad_photo_falls_back_to_text(world, feed, monkeypatch):
    async def image(url, proxy=""):
        return b"img"

    monkeypatch.setattr(world.app, "fetch_image", image)
    await feed(media=[Media("photo", "https://x/1")])
    world.tg.fail("SendPhoto", TelegramBadRequest(M, "Bad Request: PHOTO_INVALID_DIMENSIONS"))
    assert await publish_once(world.app)
    assert len(world.in_group()) == 1


async def test_second_platform_is_added_to_published_mark(world, feed):
    from helpers import add_source

    await feed()
    await publish_once(world.app)
    with world.db.session() as s:
        other = add_source(s, "max", "chan", "Канал")

    class Fake:
        async def fetch_new(self, *a):
            return [raw(STORM, platform="max", source="chan")]

    world.app.registry.extra["max", "web"] = Fake()
    await poll_source(world.app, other)
    [edit] = world.tg.of("EditMessageText")
    assert edit.chat_id == GROUP and "ВК · " in edit.text and ", MAX · " in edit.text
    assert len(world.in_group()) == 1


async def test_dry_run_sends_nothing(world, feed):
    world.set(mode="dry_run")
    await feed()
    assert not await publish_once(world.app)
    assert world.in_group() == []


async def test_setup_creates_topics_once(world):
    await world.send("/setup", user=USER, chat=GROUP)
    assert world.tg.of("CreateForumTopic") == []  # посторонний не может
    await world.send("/setup", user=OWNER, chat=GROUP)
    assert len(world.tg.of("CreateForumTopic")) == 12
    assert len(world.tg.of("CloseForumTopic")) == 1
    await world.send("/setup", user=OWNER, chat=GROUP)
    assert len(world.tg.of("CreateForumTopic")) == 12


async def test_setup_explains_disabled_topics(world):
    world.tg.forum = False
    await world.send("/setup", user=OWNER, chat=GROUP)
    assert "выключены темы" in world.tg.of("SendMessage")[-1].text


async def test_bind_existing_topic(world):
    await world.send(
        "/bind Школьные новости", user=OWNER, chat=GROUP, message_thread_id=77, is_topic_message=True
    )
    with world.db.session() as s:
        t = s.query(Topic).filter_by(title="Школьные новости").one()
        assert t.thread_id == 77 and t.key.startswith("own")
        news = by_key(s, "news").id
    await world.press(f"a:bind:{news}:77", user=USER, chat=GROUP)
    await world.press(f"a:bind:{news}:77", user=OWNER, chat=GROUP)
    with world.db.session() as s:
        assert by_key(s, "news").thread_id == 77
        assert s.query(Topic).filter_by(title="Школьные новости").one().thread_id is None


async def test_dead_image_server_does_not_slow_down_reading(world):
    """Сервер картинок бывает недоступен из России: три неудачи, и десять минут его не трогаем."""
    calls = []

    class Http:
        async def request(self, method, url, **kw):
            calls.append(kw)
            raise CollectError("нет связи")

    world.app.registry.http = Http()
    for i in range(10):
        assert await world.app.fetch_image(f"https://cdn.test/{i}", "socks5://p:1") is None
    assert len(calls) == 3 and calls[0]["tries"] == 1 and calls[0]["proxy"] == "socks5://p:1"
    assert await world.app.fetch_image("https://other.test/1") is None and len(calls) == 4
