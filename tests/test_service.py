"""Обслуживание: прямое чтение каналов, слежение за исходником, копия базы, doctor, preview, запуск."""

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from aiogram.types import (
    Chat,
    ChatMemberAdministrator,
    ChatMemberLeft,
    ChatMemberUpdated,
    Message,
    PhotoSize,
    Update,
    User,
)
from fake_tg import OWNER, USER, World
from helpers import raw, setup

from vestnik import app as appmod
from vestnik.app import care, forget_old, publish_once, watch_sources
from vestnik.bot import channels
from vestnik.collectors.base import AccessDenied, SourceInfo
from vestnik.collectors.http import Http
from vestnik.collectors.registry import Registry
from vestnik.db.models import Candidate, Post, PostStatus, Source, now
from vestnik.services import backup, intake, sources
from vestnik.services.doctor import run_checks
from vestnik.services.preview import build_page

STORM = "Штормовое предупреждение: в Маслянинском округе ожидается усиление ветра до 25 м/с"
CHANNEL = Chat(id=-100777, type="channel", title="Канал Маслянино", username="Kanal")


def channel_post(i, text=None, album=None, photo=None):
    kw = {"text": text}
    if photo:
        kw = {"caption": text, "photo": [PhotoSize(file_id=photo, file_unique_id=photo, width=9, height=9)]}
    return Message(message_id=i, date=datetime.now(UTC), chat=CHANNEL, media_group_id=album, **kw)


async def join(world, by):
    who = User(id=by, is_bot=False, first_name="Ч")
    bot = User(id=999, is_bot=True, first_name="Бот")
    rights = {
        k: False
        for k, f in ChatMemberAdministrator.model_fields.items()
        if k.startswith("can_") and f.is_required()
    }
    event = ChatMemberUpdated(
        chat=CHANNEL,
        from_user=who,
        date=datetime.now(UTC),
        old_chat_member=ChatMemberLeft(user=bot),
        new_chat_member=ChatMemberAdministrator(user=bot, is_anonymous=False, **rights),
    )
    await world.dp.feed_update(world.app.bot, Update(update_id=1, my_chat_member=event))


async def feed(world, *messages, kind="channel_post"):
    await asyncio.gather(
        *(world.dp.feed_update(world.app.bot, Update(update_id=m.message_id, **{kind: m})) for m in messages)
    )


async def test_channel_where_bot_is_admin(world, monkeypatch):
    monkeypatch.setattr(channels, "ALBUM_WAIT", 0.05)
    setup(world.db)
    await join(world, USER)  # посторонний добавил бота в свой канал
    with world.db.session() as s:
        assert s.query(Source).filter_by(platform="tg").count() == 0
    await join(world, OWNER)
    await feed(world, channel_post(5, STORM))
    await feed(
        world,
        channel_post(6, "Афиша: концерт в ДК Маслянино 5 января в 18:00", "a", "p1"),
        channel_post(7, None, "a", "p2"),
    )
    with world.db.session() as s:
        src = s.query(Source).filter_by(platform="tg").one()
        assert src.method == "bot" and src.ext_id == "kanal"
        posts = s.query(Post).order_by(Post.id).all()
        assert [(p.ext_id, len(p.media), p.url) for p in posts] == [
            ("5", 0, "https://t.me/kanal/5"),
            ("6", 2, "https://t.me/kanal/6"),
        ]
        assert not channels._albums
    await feed(world, channel_post(5, "Отбой штормового предупреждения"), kind="edited_channel_post")
    assert "изменён" in world.screen(OWNER)


class Origin:
    """Площадка, которая отдаёт исходный пост заново."""

    def __init__(self, answer):
        self.answer = answer

    async def fetch_one(self, src, post):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.parametrize(
    "answer,state,word",
    [
        (None, "deleted", "удалён"),
        ("Отбой, ветра не будет, предупреждение снято", "edited", "изменён"),
        (STORM, "ok", ""),
        (AccessDenied("закрыто"), "ok", ""),
    ],
)
async def test_source_post_is_watched_for_48_hours(world, answer, state, word):
    sid = setup(world.db)
    await intake.take(world.db, sid, [raw(STORM)], False)
    assert await publish_once(world.app)
    fresh = raw(answer) if isinstance(answer, str) else answer
    world.app.registry.extra["vk", "web"] = Origin(fresh)
    before = len(world.tg.of("SendMessage"))
    await watch_sources(world.app)
    await watch_sources(world.app)  # второй раз не беспокоит
    with world.db.session() as s:
        assert s.query(Post).one().source_state == state
    assert len(world.tg.of("SendMessage")) - before == bool(word)
    if word:
        assert word in world.screen(OWNER) and "Убрать из группы" in world.buttons(OWNER)[0]


async def test_care_makes_daily_backup_and_forgets_old_rejected(world, monkeypatch):
    sid = setup(world.db)
    await intake.take(world.db, sid, [raw(STORM)], False)
    with world.db.session() as s:
        p = s.query(Post).one()
        p.status, p.created_at = PostStatus.REJECTED, now() - timedelta(days=40)
    env = world.app.env
    path = backup.make(env)
    copy = sqlite3.connect(path)
    assert copy.execute("select count(*) from posts").fetchone() == (1,)
    copy.close()
    assert backup.made_today(env)
    for i in range(9):
        (env.backup_dir / f"vestnik-2020010{i}-000000.db").touch()
    backup.make(env)
    assert len(list(env.backup_dir.glob("*.db"))) == backup.KEEP and path.exists()
    forget_old(world.app)
    with world.db.session() as s:
        p = s.query(Post).one()
        assert p.raw_text == p.body == "" and p.text_hash

    async def broken(app):
        raise RuntimeError("x")

    monkeypatch.setattr(appmod, "watch_sources", broken)
    await care(world.app)  # сбой одной работы не мешает остальным, владелец узнаёт
    assert "broken" in world.screen(OWNER)


async def test_candidates_from_reposts_and_links(db):
    sid = setup(db)
    posts = [
        raw(STORM, is_repost=True, repost_of="https://vk.com/wall-99_1"),
        raw("Подробности о ремонте дорог в Маслянино: https://t.me/dorogi_nso и https://vk.com/id5"),
    ]
    await intake.take(db, sid, posts, False)
    with db.session() as s:
        assert {(c.platform, c.ext_id) for c in s.query(Candidate)} == {("vk", "-99"), ("tg", "dorogi_nso")}


async def test_doctor_explains_in_russian(world):
    def texts(checks):
        return [c.text for c in checks if not c.ok]

    bad = texts(await run_checks(world.app))
    assert any("/setup" in t for t in bad) and any("Источников нет" in t for t in bad)
    world.tg.forum = False
    assert any("темы выключены" in t for t in texts(await run_checks(world.app)))
    world.tg.forum = True
    sid = setup(world.db)
    world.app.registry.extra["vk", "web"] = type(
        "R", (), {"fetch_new": lambda *a: (_ for _ in ()).throw(AccessDenied("стена закрыта"))}
    )()
    bad = texts(await run_checks(world.app, deep=True))
    assert any("стена закрыта" in t for t in bad) and sid


async def test_doctor_without_token(world):
    world.app.bot = None
    assert any("BOT_TOKEN" in c.text for c in await run_checks(world.app))


CARDS = """<div class="tgme_channel_info_header_title">Канал Маслянино</div><section class="tgme_channel_history">{}</section>"""
CARD = """<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="kanal/{i}">
<div class="tgme_widget_message_text">{text}</div>
<a class="tgme_widget_message_date" href="#"><time datetime="2026-12-30T0{i}:00:00+00:00"></time></a></div></div>"""


async def test_preview_page_shows_everything(fake_http):
    texts = [
        STORM + " &lt;script&gt;",
        "Натяжные потолки от производителя! Скидка 30%, звоните, замер бесплатно, рассрочка",
        "Ищу того, кто знает эту девушку, расскажите анонимно, что про неё говорят",
        STORM + " &lt;script&gt;",
    ]
    html = CARDS.format("".join(CARD.format(i=i, text=t) for i, t in enumerate(texts, 1)))
    reg = Registry(http=fake_http(lambda r: httpx.Response(200, text=html)))
    info, results = await sources.preview_link(reg, "https://t.me/kanal")
    page = build_page(info, results)
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert "ТГ · <a" in page or "Telegram · <a" in page
    assert "отсеяно" in page and "[текст скрыт]" in page and "девушку" not in page and "повтор" in page
    assert isinstance(info, SourceInfo)
    own = build_page(info, results, own_topic=True)
    assert "Telegram · <a" not in own.split("<h2>", 1)[1] and "ТГ · <a" not in own


async def test_whole_process_starts_works_and_stops(tmp_path, monkeypatch):
    """`main` целиком: запуск, опрос источника, публикация, плавная остановка."""

    def site(request):
        body = CARDS.format(CARD.format(i=1, text=STORM).replace("2026-12-30T01", f"{now():%Y-%m-%dT%H}"))
        return httpx.Response(200, text=body)

    world = World(tmp_path, http=Http(min_gap=0, transport=httpx.MockTransport(site)))
    sid = setup(world.db, "auto", platform="tg", ext_id="kanal")
    monkeypatch.setattr(appmod, "make_app", lambda env: world.app)
    monkeypatch.setattr(appmod, "POLL_EVERY", 0.05)

    async def polling(bot, **kw):
        assert {"message", "callback_query", "channel_post", "my_chat_member"} <= set(kw["allowed_updates"])
        for _ in range(100):
            if world.in_group():
                return  # как будто нажали Ctrl+C
            await asyncio.sleep(0.05)

    real = appmod.make_dispatcher

    def dispatcher(app):
        dp = real(app)
        dp.start_polling = polling
        return dp

    monkeypatch.setattr(appmod, "make_dispatcher", dispatcher)
    await asyncio.wait_for(appmod.main(world.app.env), 20)
    assert len(world.in_group()) == 1 and sid
    leftovers = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    await asyncio.sleep(0.1)
    assert all(t.done() for t in leftovers)
