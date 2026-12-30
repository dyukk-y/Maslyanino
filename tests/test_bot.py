"""Сценарии в личке: пульт, житель, реклама."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from fake_tg import GROUP, MOD, OWNER, USER
from helpers import raw, setup

from vestnik.app import publish_once
from vestnik.collectors.base import SourceInfo
from vestnik.db.models import (
    AdRequest,
    Listing,
    Notice,
    Post,
    PostStatus,
    Publication,
    Role,
    Source,
    Subscription,
    User,
    now,
)
from vestnik.services import adrequests, intake, listings, settings, subscriptions
from vestnik.services.topics import by_key

NEWS = "Администрация Маслянинского округа сообщает: завершён ремонт моста через Бердь"


class FakeChannel:
    platform = "tg"

    def __init__(self, posts):
        self.posts = posts

    async def check(self, ext_id):
        return SourceInfo("tg", ext_id, f"https://t.me/{ext_id}", f"Канал {ext_id} Маслянино")

    async def fetch_new(self, ext_id, cursor="", limit=20):
        return self.posts[-limit:]


@pytest.fixture
def team(world):
    with world.db.session() as s:
        s.add_all(
            [User(id=MOD, role=Role.MODERATOR), User(id=3, role=Role.EDITOR), User(id=4, role=Role.ADMIN)]
        )
    return world


def test_every_button_leads_somewhere():
    from vestnik.bot import routers
    from vestnik.bot.ui import REPLIES, SCREENS

    routers()
    code = "\n".join(p.read_text() for p in Path("vestnik").rglob("*.py"))
    used = set(re.findall(r'\bbtn\(\s*(?:f?"[^"]*"|[^,"]*(?:"[^"]*"[^,"]*)*),\s*"(\w+)"', code))
    assert len(used) > 60 and used - set(SCREENS) - {"bind", "human"} == set()
    asked = set(re.findall(r'(?:\.ask\(\s*|step\(\s*ctx,\s*)"(\w+)"', code))
    assert len(asked) > 20 and asked - set(REPLIES) == set()


def test_staff_screens_have_permissions():
    from vestnik.bot.ui import REPLIES, SCREENS

    for table in (SCREENS, REPLIES):
        for name, (permission, fn) in table.items():
            if ".admin." in fn.__module__ or ".moderation." in fn.__module__:
                assert permission or name == "adm", name


async def test_stranger_cannot_use_admin_buttons(team):
    for data in (
        "a:stop:1:",
        "a:mode:0:auto",
        "a:role:50:admin",
        "a:srcs:0:",
        "a:mod:0:",
        "a:ads:0:",
        "a:bak:0:",
    ):
        await team.press(data, user=USER)
        assert "Недостаточно прав" in team.toast()
    await team.press("a:mode:0:auto", user=4)  # админ не владелец
    assert "Недостаточно прав" in team.toast()
    with team.db.session() as s:
        assert settings.get(s, "mode") == "dry_run" and not settings.get(s, "stopped")


async def test_rights_checked_again_on_text_answer(team):
    await team.press("a:srcadd:0:", user=4)
    with team.db.session() as s:
        s.get(User, 4).role = Role.USER
    await team.send("https://t.me/abcd", user=4)
    assert "Недостаточно прав" in team.screen(4)


async def test_owner_adds_source_by_link(team):
    w = team
    posts = [
        raw(NEWS, platform="tg", source="mchan"),
        raw("Маникюр, скидка 20%, запись в личку", platform="tg", source="mchan"),
        raw("Расскажите про Катю Иванову", platform="tg", source="mchan"),
    ]
    w.app.registry.extra["tg", ""] = w.app.registry.extra["tg", "web"] = FakeChannel(posts)
    await w.send("https://t.me/mchan", user=OWNER)
    text = w.screen(OWNER)
    assert (
        "вышло бы → 📰 Новости округа" in text
        and "отсеяно" in text
        and "Катю" not in text
        and "[текст скрыт]" in text
    )
    with w.db.session() as s:
        assert not s.query(Source).one().enabled  # до решения владельца ничего не собираем
    await w.tap("Своя тема", OWNER)
    with w.db.session() as s:
        src = s.query(Source).one()
        assert src.enabled and src.topic.key.startswith("own") and src.topic.thread_id
    await w.send("https://t.me/mchan", user=OWNER)
    with w.db.session() as s:
        assert s.query(Source).count() == 1


async def test_many_links_and_export_import(team):
    team.app.registry.extra["tg", ""] = team.app.registry.extra["tg", "web"] = FakeChannel([raw(NEWS)])
    await team.press("a:srcadd:0:", user=OWNER)
    await team.send("https://t.me/aaaa\nhttps://t.me/bbbb мусор https://t.me/+secret", user=OWNER)
    from vestnik.services.sources import export_csv, read_csv

    with team.db.session() as s:
        assert s.query(Source).count() == 2
        rows = read_csv(export_csv(s))
        assert [r["url"] for r in rows] == ["https://t.me/aaaa", "https://t.me/bbbb"]


async def test_moderation_card(team):
    sid = setup(team.db, "review")
    [a] = await intake.take(team.db, sid, [raw(NEWS)], False)
    await team.press("a:mod:0:", user=MOD)
    assert f"Пост №{a}" in team.screen(MOD) and "ВК · <a" in team.screen(MOD)
    await team.press(f"a:medit:{a}:", user=MOD)
    await team.send("Мост открыт\nПроезд свободен.", user=MOD)
    assert "<b>Мост открыт</b>" in team.screen(MOD)
    await team.press(f"a:mok:{a}:", user=MOD)
    await team.press(f"a:mok:{a}:", user=OWNER)  # второй модератор и двойное нажатие
    assert team.toast() == "Уже обработано."
    with team.db.session() as s:
        assert s.query(Publication).count() == 1
    assert await publish_once(team.app)
    assert "Мост открыт" in team.in_group()[0].text


async def test_editor_can_edit_but_not_publish(team):
    sid = setup(team.db, "review")
    [a] = await intake.take(team.db, sid, [raw(NEWS)], False)
    await team.press("a:mod:0:", user=3)
    assert "✏️ Правка" in team.buttons(3) and "✅ Опубликовать" not in team.buttons(3)
    await team.press(f"a:mok:{a}:", user=3)
    assert "Недостаточно прав" in team.toast()


async def test_rejected_log_and_return(team):
    sid = setup(team.db, "review")
    await intake.take(
        team.db, sid, [raw("Маникюр, скидка 20%, запись в личку"), raw("Расскажите про Катю Иванову")], False
    )
    await team.press("a:rej:0:", user=OWNER)
    text = team.screen(OWNER)
    assert "реклама" in text and "[текст не хранится]" in text and "Катю" not in text
    await team.tap("↩️ Вернуть", OWNER)
    with team.db.session() as s:
        assert [p.status for p in s.query(Post).order_by(Post.id)] == [
            PostStatus.REVIEW,
            PostStatus.FORBIDDEN,
        ]


async def test_stop_switch_and_settings(team):
    await team.send("/admin", user=OWNER)
    await team.tap("СТОП-КРАН", OWNER)
    with team.db.session() as s:
        assert settings.get(s, "stopped")
    await team.press("a:set:0:", user=OWNER)
    await team.send("abc", user=OWNER)
    assert "целое число" in team.screen(OWNER)
    await team.send("25", user=OWNER)
    with team.db.session() as s:
        assert settings.get(s, "post_interval_min") == 25


@pytest.mark.parametrize(
    "name",
    [
        "adm",
        "sum",
        "sets",
        "roles",
        "log",
        "health",
        "srcs",
        "tops",
        "q",
        "rej",
        "ads",
        "reps",
        "cand",
        "dadm",
        "mode",
        "mod",
    ],
)
async def test_every_section_opens_on_empty_base(world, name):
    await world.press(f"a:{name}:0:", user=OWNER)
    assert world.tg.of("EditMessageText") or world.tg.of("SendMessage")


async def test_queue_screen(team):
    sid = setup(team.db)
    await intake.take(
        team.db, sid, [raw(NEWS), raw("В Доме культуры Маслянино состоится концерт, начало в 18:00")], False
    )
    await team.press("a:q:0:", user=OWNER)
    await team.tap("2 ⬆️ первым", OWNER)
    assert "1. В Доме культуры" in team.screen(OWNER)
    await team.tap("1 ✖️ снять", OWNER)
    with team.db.session() as s:
        assert s.query(Post).filter_by(status=PostStatus.REVIEW).count() == 1


async def test_broadcast_with_preview(team):
    await team.press("a:bc:0:", user=OWNER)
    await team.send("Завтра <важно>", user=OWNER)
    assert "Предпросмотр" in team.screen(OWNER) and "&lt;важно&gt;" in team.screen(OWNER)
    await team.tap("Отправить всем", OWNER)
    import asyncio

    await asyncio.sleep(0.4)
    assert team.screen(MOD) == "Завтра &lt;важно&gt;"
    await team.press("a:bcgo:0:", user=OWNER)
    assert "уже отправлена" in team.toast()


# --- житель ---


async def test_listing_full_path(team):
    setup(team.db, "review")
    w = team
    await w.send("/start")
    await w.tap("Подать объявление")
    await w.tap("Продам")
    await w.send("коротко")
    assert "от 10" in w.screen()
    await w.send("Продам детскую коляску, состояние хорошее")
    await w.send(photo="f1", media_group_id="g")
    await w.send(photo="f2", media_group_id="g")
    await w.tap("Дальше")
    await w.send("3000 ₽")
    await w.tap("Маслянино")
    await w.send("8 900 000-00-00")
    assert "Так увидят в группе" in w.screen() and "Цена: 3000 ₽" in w.screen() and "Фото: 2" in w.screen()
    await w.tap("Отправить на проверку")
    await w.press("a:lsend:0:")
    assert "Уже отправлено" in w.toast()
    with w.db.session() as s:
        row = s.query(Listing).one()
        lid, pid = row.id, row.post_id
        post = s.get(Post, pid)
        assert post.topic.key == "market" and post.author_id == USER and post.status == PostStatus.REVIEW
    await w.press(f"a:mok:{pid}:", user=MOD)
    assert "одобрено" in w.screen(USER)
    assert await publish_once(w.app)
    [album] = w.tg.of("SendMediaGroup")
    assert "ВК ·" not in album.media[0].caption and str(USER) not in album.media[0].caption

    await w.press(f"a:lbump:{lid}:")
    assert "раз в 3 дня" in w.toast()
    with w.db.session() as s:
        s.get(Listing, lid).created_at = now() - timedelta(days=4)
        s.query(Publication).one().sent_at = now() - timedelta(days=4)
    await w.press(f"a:lbump:{lid}:")
    assert len(w.tg.of("DeleteMessages")) == 1 and await publish_once(w.app)

    await w.press(f"a:lclose:{lid}:", user=777)  # чужое объявление
    assert "уже закрыто" in w.toast()
    await w.press("a:mine:0:")
    await w.tap("Продано")
    assert w.tg.of("EditMessageCaption")[-1].caption.startswith("<b>✅ Продано.")
    with w.db.session() as s:
        assert s.get(Listing, lid).status == "closed"


async def test_listing_expires_with_reminder(team):
    setup(team.db, "review")
    with team.db.session() as s:
        row = listings.submit(s, USER, "sell", "Продам велосипед почти новый", [], "", "", "@ivan")
        row.status, row.expires_at = "active", now() + timedelta(hours=5)
        lid = row.id
    await listings.expire(team.app)
    await listings.expire(team.app)
    assert len([c for c in team.tg.of("SendMessage") if c.chat_id == USER]) == 1
    await team.tap("Продлить")
    with team.db.session() as s:
        row = s.get(Listing, lid)
        assert row.expires_at > now() + timedelta(days=13)
        row.expires_at = now() - timedelta(minutes=1)
    await listings.expire(team.app)
    with team.db.session() as s:
        assert s.get(Listing, lid).status == "expired"


async def test_forbidden_listing_is_refused(team):
    setup(team.db)
    with team.db.session() as s, pytest.raises(listings.Refused):
        listings.submit_news(s, USER, "Расскажите про Катю Иванову из 9 класса", [])


async def test_resident_news_is_anonymous(team):
    setup(team.db, "review")
    await team.press("a:news:0:")
    await team.send("В Маслянино на улице Ленина упало дерево и перекрыло дорогу")
    await team.tap("Отправить")
    with team.db.session() as s:
        post = s.query(Post).one()
        pid = post.id
    await team.press(f"a:mcard:{pid}:", user=MOD)
    assert f"<code>{USER}</code>" in team.screen(MOD)
    await team.press(f"a:mok:{pid}:", user=MOD)
    await publish_once(team.app)
    [msg] = team.in_group()
    assert str(USER) not in msg.text and "<i>" not in msg.text


async def test_search_question_and_no_invention(team):
    sid = setup(team.db)
    await intake.take(
        team.db,
        sid,
        [raw("Экстренное предупреждение: отключение воды в Маслянино завтра, режим повышенной готовности")],
        False,
    )
    await publish_once(team.app)
    await team.send("когда отключат воду?")
    assert "https://t.me/c/1234567890/" in team.screen() and f"{now():%Y}" in team.screen()
    await team.send("динозавры")  # следующее сообщение — тоже поиск
    assert "ничего нет" in team.screen()


async def test_subscriptions_notice_quiet_and_digest(team):
    sid = setup(team.db)
    await team.send("/start")
    await team.press("a:subword:0:")
    await team.send("коровы, ветер")
    with team.db.session() as s:
        assert {x.value for x in s.query(Subscription)} == {"корова", "ветер"}
        u = s.get(User, USER)
        u.quiet_from = u.quiet_to = 0
    await intake.take(
        team.db, sid, [raw("Штормовое предупреждение: в Маслянинском округе ожидается усиление ветра")], False
    )
    await publish_once(team.app)
    await subscriptions.deliver(team.app)
    await subscriptions.deliver(team.app)
    assert len([c for c in team.tg.of("SendMessage") if c.chat_id == USER and "🔔" in c.text]) == 1
    with team.db.session() as s:
        u = s.get(User, USER)
        u.digest = "morning"
        u.quiet_from, u.quiet_to = 23, 7
        from datetime import datetime

        from vestnik.config import TZ

        night = datetime(2026, 12, 30, 2, tzinfo=TZ)
        assert subscriptions.quiet_until(u, night).astimezone(TZ).hour == 7
        s.query(Notice).delete()
        assert subscriptions.on_published(s, s.query(Post).one().id) == 0  # получит в дайджесте
    morning = datetime(2026, 12, 30, 8, 5, tzinfo=TZ)
    await subscriptions.digests(team.app, morning)
    await subscriptions.digests(team.app, morning)
    assert len([c for c in team.tg.of("SendMessage") if c.chat_id == USER and "Дайджест" in c.text]) == 1


async def test_remove_post_about_me(team):
    sid = setup(team.db)
    [a] = await intake.take(team.db, sid, [raw("Экстренное предупреждение: паводок в Маслянино")], False)
    await publish_once(team.app)
    with team.db.session() as s:
        mid = s.query(Publication).one().message_ids[0]
    await team.press("a:about:0:")
    await team.send(f"https://t.me/c/1234567890/5/{mid}")
    assert "передал модератору" in team.screen()
    await team.tap("Убрать пост", MOD)
    assert team.tg.of("DeleteMessages")[0].message_ids == [mid]
    with team.db.session() as s:
        p = s.get(Post, a)
        assert p.status == PostStatus.REMOVED and not p.raw_text and p.text_hash


async def test_wipe_my_data(team):
    setup(team.db, "review")
    await team.send("/start")
    with team.db.session() as s:
        listings.submit(s, USER, "sell", "Продам велосипед почти новый", [], "", "", "@ivan")
        subscriptions.toggle_topic(s, USER, "news")
        adrequests.create(s, USER, subject="a", text="b")
    await team.press("a:wipe:0:yes")
    with team.db.session() as s:
        assert s.get(User, USER) is None
        assert s.query(Listing).count() == s.query(Subscription).count() == s.query(AdRequest).count() == 0
        assert s.query(Post).one().author_id is None


async def test_directory(team):
    await team.press("a:dir:0:sos")
    assert "проверенных данных ещё нет" in team.screen()
    await team.press("a:dadd:0:utilities", user=3)
    await team.send("Водоканал\n+7 000 000-00-00\n-\nбез ссылки", user=3)
    assert "официальную страницу" in team.screen(3)
    await team.send("Водоканал аварийная служба\n+7 000 000-00-00\n-\nhttps://example.test/", user=3)
    await team.press("a:dir:0:utilities")
    assert "проверено" in team.screen() and "Водоканал" in team.screen()
    await team.send("телефон водоканала")
    assert "Из справочника" in team.screen()


# --- реклама ---


async def test_ad_request_full_path(team):
    w = team
    await w.send("/start")
    await w.tap("Реклама")
    await w.tap("Оставить заявку")
    await w.send("Пекарня")
    await w.send("Свежий хлеб каждый день, ждём вас!")
    await w.send(photo="pic")
    await w.tap("Дальше")
    await w.send("1–3 января")
    await w.send("@bakery")
    assert "Проверьте заявку" in w.screen()
    await w.tap("Отправить")
    assert "Новая заявка" in w.screen(OWNER) and "Новая заявка" in w.screen(4)
    assert w.screen(MOD) == ""  # модератору реклама не нужна

    await w.tap("Взять в работу", OWNER)
    assert "взята в работу" in w.screen()
    await w.press("a:adgo:1:work", user=4)
    assert "уже обработали" in w.toast()
    await w.press("a:adask:1:", user=OWNER)
    await w.send("Какой адрес?", user=OWNER)
    assert "Какой адрес?" in w.screen()
    await w.tap("Ответить")
    await w.send("Ленина, 1")
    assert "Ленина, 1" in w.screen(OWNER)
    await w.press("a:adre:1:", user=777)
    assert "не найдена" in w.toast()
    await w.press("a:adpost:1:", user=OWNER)
    [photo] = [c for c in w.tg.of("SendPhoto") if c.chat_id == OWNER]
    assert photo.caption == "Свежий хлеб каждый день, ждём вас!" and photo.reply_markup is None
    await w.press("a:adgo:1:done", user=OWNER)
    assert "опубликована" in w.screen()
    assert w.in_group() == []  # сам бот рекламу не публикует


async def test_ad_reject_and_reminder(team):
    with team.db.session() as s:
        for n in "ab":
            adrequests.create(s, USER, subject=n, text="текст рекламы")
        s.query(AdRequest).filter_by(id=2).update({"updated_at": now() - timedelta(days=2)})
    await team.press("a:adno:1:", user=OWNER)
    await team.send("Не подходит", user=OWNER)
    assert "Причина: Не подходит" in team.screen()
    await adrequests.remind(team.app)
    await adrequests.remind(team.app)
    notes = [c for c in team.tg.of("SendMessage") if c.chat_id == OWNER and "ждут ответа" in c.text]
    assert len(notes) == 1 and "№2" in notes[0].text and "№1" not in notes[0].text


def test_topic_keys_are_stable(db):
    setup(db)
    with db.session() as s:
        assert all(by_key(s, t) for _, t, _ in listings.KINDS.values())
        assert GROUP < 0
