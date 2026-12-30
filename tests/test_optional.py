"""Необязательные модули: языковая модель, MAX Bot API, Telethon. Всё без сети."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace as NS

import httpx
import pytest
from fake_tg import OWNER
from helpers import raw, setup

from vestnik.collectors.base import AccessDenied, LayoutChanged, RateLimited
from vestnik.collectors.max_bot import MaxBotCollector
from vestnik.collectors.registry import Registry
from vestnik.db.models import Post, PostStatus, Source
from vestnik.services import intake, llm, optional, settings

VAGUE = "Добрый день, уважаемые друзья, рады видеть вас снова в селе Маслянино"
TOPICS = {"news": "Новости", "events": "Афиша"}


class FakeModel:
    def __init__(
        self,
        answer='{"topic": "events", "sure": 90, "private": false}',
        stop="end_turn",
        error=None,
        tokens=(900, 100),
    ):
        self.answer, self.stop, self.error, self.tokens = answer, stop, error, tokens
        self.calls = []
        self.messages = self

    async def create(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return NS(
            stop_reason=self.stop,
            content=[NS(type="thinking", thinking=""), NS(type="text", text=self.answer)],
            usage=NS(input_tokens=self.tokens[0], output_tokens=self.tokens[1]),
        )


async def test_model_answers_strict_json_and_spend_is_counted(db):
    fake = FakeModel()
    choice = await llm.TopicModel(db, fake).choose("текст", TOPICS)
    assert (choice.key, choice.confidence) == ("events", 90)
    schema = fake.calls[0]["output_config"]["format"]["schema"]
    assert schema["properties"]["topic"]["enum"] == ["news", "events"] and not schema["additionalProperties"]
    with db.session() as s:
        # 900 × 4 $ + 100 × 20 $ за миллион, курс 100
        assert llm.spent_today(s) == pytest.approx(0.56)


@pytest.mark.parametrize(
    "kw",
    [
        {"answer": "не JSON"},
        {"answer": '{"topic": "чужая", "sure": 90, "private": false}'},
        {"answer": '{"topic": "news", "sure": 900, "private": false}'},
        {"answer": '{"topic": "news", "sure": true, "private": false}'},
        {"answer": '{"topic": "news", "sure": 90}'},
        {"answer": '{"topic": "news", "sure": 95, "private": true}'},
        {"stop": "refusal"},
        {"stop": "max_tokens"},
        {"stop": "schema_enforcement_failed"},
        {"error": RuntimeError("сеть")},
    ],
)
async def test_any_trouble_means_no_decision(db, kw):
    assert await llm.TopicModel(db, FakeModel(**kw)).choose("текст", TOPICS) is None


async def test_daily_limit_is_never_exceeded(db):
    with db.session() as s:
        settings.put(s, "llm_daily_limit_rub", 10)
    fake = FakeModel(tokens=(1000, 2000))  # 4,4 ₽ за вопрос
    model = llm.TopicModel(db, fake)
    for _ in range(6):
        await model.choose("текст", TOPICS)
    with db.session() as s:
        assert llm.spent_today(s) <= 10
    assert 0 < len(fake.calls) < 6
    with db.session() as s:
        settings.put(s, "llm_daily_limit_rub", 0)
    before = len(fake.calls)
    assert await model.choose("текст", TOPICS) is None and len(fake.calls) == before


async def test_model_decides_only_doubtful_topic(db):
    sid = setup(db)
    asked = []

    async def ask(text, topics):
        asked.append(text)
        return await llm.TopicModel(db, FakeModel()).choose(text, topics)

    await intake.take(db, sid, [raw(VAGUE)], False, None, ask)
    # ясная тема, реклама, запрещённое и «только вручную» наружу не уходят
    await intake.take(
        db,
        sid,
        [
            raw("Штормовое предупреждение: в Маслянинском округе ожидается усиление ветра до 25 м/с"),
            raw("Натяжные потолки от производителя! Скидка 30%, звоните, замер бесплатно, рассрочка"),
            raw("Пропал человек, в Маслянино ищут мужчину 1960 года рождения, ушёл из дома"),
        ],
        False,
        None,
        ask,
    )
    assert asked == [VAGUE]
    with db.session() as s:
        post = s.query(Post).order_by(Post.id).first()
        assert post.topic.key == "events" and post.status == PostStatus.QUEUED


async def test_unsure_model_leaves_post_to_moderator(db):
    sid = setup(db)
    ask = llm.TopicModel(db, FakeModel('{"topic": "events", "sure": 40, "private": false}')).choose
    await intake.take(db, sid, [raw(VAGUE)], False, None, ask)
    with db.session() as s:
        assert s.query(Post).one().status == PostStatus.REVIEW


# --- MAX Bot API ---


def message(n, text, **kw):
    return {
        "timestamp": 1_798_600_000_000 + n,
        "recipient": {"chat_id": -77, "chat_type": "channel"},
        "body": {"mid": f"mid.{n}", "seq": n, "text": text, "attachments": kw.pop("attachments", None)},
        "url": f"https://max.ru/kanal/post{n}",
        **kw,
    }


def max_api(request: httpx.Request) -> httpx.Response:
    assert request.headers["authorization"] == "ключ".encode().hex() and "access_token" not in str(
        request.url
    )
    path, q = request.url.path, request.url.params
    if path == "/updates":
        if q.get("marker"):
            return httpx.Response(200, json={"updates": [], "marker": 8})
        ups = [
            {"update_type": "bot_added", "chat_id": -77, "is_channel": True},
            {"update_type": "bot_added", "chat_id": -78, "is_channel": False},
        ]
        return httpx.Response(200, json={"updates": ups, "marker": 7})
    if path == "/chats/-77":
        chat = {"chat_id": -77, "type": "channel", "status": "active", "title": "Канал Маслянино"}
        return httpx.Response(200, json=chat | {"link": "https://max.ru/kanal"})
    if path == "/messages":
        assert q["chat_id"] == "-77"
        photo = [{"type": "image", "payload": {"url": "https://i.max.ru/1", "token": "t", "photo_id": 1}}]
        inner = {"type": "forward", "message": {"mid": "x", "seq": 1, "text": "Исходный текст"}}
        msgs = [message(2, None, link=inner), message(1, "Первый пост", attachments=photo)]
        return httpx.Response(200, json={"messages": msgs})
    if path == "/messages/mid.1":
        return httpx.Response(200, json=message(1, "Первый пост"))
    return httpx.Response(404, json={"code": "not.found"})


@pytest.fixture
def max_bot(fake_http):
    return MaxBotCollector(fake_http(max_api), "ключ".encode().hex())


async def test_max_bot_reads_channel(max_bot):
    info = await max_bot.check("-77")
    assert (info.title, info.method, info.url) == ("Канал Маслянино", "botapi", "https://max.ru/kanal")
    first, second = await max_bot.fetch_new("-77")
    assert first.text == "Первый пост" and first.media[0].url == "https://i.max.ru/1"
    assert first.url == "https://max.ru/kanal/post1" and first.published_at.tzinfo is not None
    assert second.is_repost and second.text == "Исходный текст"
    assert [p.ext_id for p in await max_bot.fetch_new("-77", "1798600000001")] == ["mid.2"]
    assert (await max_bot.fetch_one("-77", "mid.1")).text == "Первый пост"
    assert await max_bot.fetch_one("-77", "mid.9") is None
    with pytest.raises(AccessDenied):
        await max_bot.check("-99")
    with pytest.raises(AccessDenied, match="админом"):
        await max_bot.check("kanal")


async def test_max_bot_notices_changed_format(fake_http):
    bad = MaxBotCollector(fake_http(lambda r: httpx.Response(200, json={"items": []})), "k")
    with pytest.raises(LayoutChanged):
        await bad.fetch_new("-77")


async def test_max_channel_appears_paused_once(world, max_bot):
    world.app.registry.extra["max", "botapi"] = max_bot
    await optional.max_channels(world.app)
    await optional.max_channels(world.app)
    with world.db.session() as s:
        src = s.query(Source).one()
        assert (src.ext_id, src.method, src.enabled, src.is_local) == ("-77", "botapi", False, True)
    assert "Канал Маслянино" in world.screen(OWNER)
    assert len(world.tg.of("SendMessage")) == 1


async def test_without_keys_nothing_is_attached(world):
    assert await optional.attach(world.app) == []
    assert world.app.ask_topic is None and not world.app.registry.extra


# --- Telethon ---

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


async def test_link_falls_back_to_optional_reader(fake_http):
    """Канал без веб-просмотра: обычный способ отказал, подключённый аккаунт прочитал."""

    class Reader:
        async def check(self, ext_id):
            return NS(method="telethon")

    reg = Registry(http=fake_http(lambda r: httpx.Response(302, headers={"location": "/x"})))
    with pytest.raises(AccessDenied, match="веб-просмотр"):
        await reg.find("tg", "kanal")
    reg.extra["tg", "telethon"] = Reader()
    assert (await reg.find("tg", "kanal")).method == "telethon"


def test_schema_is_plain_json():
    json.dumps(llm._schema(list(TOPICS)))
