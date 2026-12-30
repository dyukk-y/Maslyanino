"""Модерация чата: спам, флуд, жалобы, лестница, отмена."""

from datetime import UTC, datetime, timedelta

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import BanChatMember
from aiogram.types import (
    Chat,
    ChatMemberLeft,
    ChatMemberMember,
    ChatMemberUpdated,
    Message,
    MessageEntity,
    Update,
)
from aiogram.types import User as TgUser
from fake_tg import GROUP, OWNER, USER
from helpers import setup

from vestnik.bot.moderation import guard, punish
from vestnik.db.models import ActionLog, ChatMember, Penalty, Report, now
from vestnik.services import chatguard
from vestnik.services.topics import by_key

SPAM = "Заработок на дому без вложений, доход от 5000 в день, пишите в лс"


@pytest.fixture
def chat(world):
    setup(world.db)
    world.set(chat_guard=True)
    guard.flood = chatguard.Flood()
    guard._joins.clear()
    guard._hints.clear()
    guard._raid_until = 0.0
    punish._admins.clear()
    return world


async def say(w, text, user=USER, thread="talk", **kw):
    with w.db.session() as s:
        tid = by_key(s, thread).thread_id if thread != "talk" else None
    return await w.send(text, user=user, chat=GROUP, message_thread_id=tid, **kw)


async def join(w, uid):
    u = TgUser(id=uid, is_bot=False, first_name=f"Н{uid}")
    ev = ChatMemberUpdated(
        chat=Chat(id=GROUP, type="supergroup"),
        from_user=u,
        date=datetime.now(UTC),
        old_chat_member=ChatMemberLeft(user=u),
        new_chat_member=ChatMemberMember(user=u),
    )
    await w.dp.feed_update(w.app.bot, Update(update_id=uid, chat_member=ev))


async def test_guard_is_off_by_default(chat):
    chat.set(chat_guard=False)
    await say(chat, SPAM)
    assert chat.tg.of("DeleteMessage", "RestrictChatMember", "BanChatMember") == []


async def test_spam_ladder_and_undo(chat):
    kinds = []
    for _ in range(4):
        await say(chat, SPAM)
        with chat.db.session() as s:
            kinds.append(s.query(Penalty).order_by(Penalty.id.desc()).first().kind)
    assert kinds == ["warn", "mute", "mute", "ban"]
    assert len(chat.tg.of("DeleteMessage")) == 4 and len(chat.tg.of("BanChatMember")) == 1

    await chat.tap("Отменить", OWNER)
    assert len(chat.tg.of("UnbanChatMember")) == 1
    with chat.db.session() as s:
        action = s.query(ActionLog).filter_by(action="chat.ban").one()
        assert action.undone and chatguard.active_warnings(s, USER) == 3
        aid = action.id
    await chat.press(f"a:undo:{aid}:", user=OWNER)
    assert "Уже отменено" in chat.toast() and len(chat.tg.of("UnbanChatMember")) == 1


async def test_warnings_burn_out(chat):
    with chat.db.session() as s:
        s.add_all([Penalty(user_id=USER, kind="warn", at=now() - timedelta(days=31)) for _ in range(5)])
        s.flush()
        assert chatguard.active_warnings(s, USER) == 0
        assert chatguard.next_step(s, USER, "x").kind == "warn"


async def test_admins_and_staff_are_untouchable(chat):
    chat.tg.admins = [OWNER, 77]
    for uid in (OWNER, 77):
        for _ in range(10):
            await say(chat, SPAM, user=uid)
    assert chat.tg.of("DeleteMessage", "RestrictChatMember", "BanChatMember") == []


async def test_flood_once_per_burst(chat):
    for i in range(8):
        await say(chat, f"сообщение {i}")
    with chat.db.session() as s:
        assert s.query(Penalty).filter_by(user_id=USER).count() == 1
    assert len(chat.tg.of("DeleteMessage")) == 1


async def test_album_is_not_flood(chat):
    for i in range(10):
        await say(chat, "коляска" if i == 0 else None, photo=f"p{i}", media_group_id="one")
    with chat.db.session() as s:
        assert s.query(Penalty).count() == 0


@pytest.mark.parametrize(
    "text",
    [
        "Всем привет, как дела с дорогой на Елбань?",
        "Посоветуйте, где сделать маникюр?",
        "Продам коляску, 3000 рублей, звоните вечером",
        "Согласен, давно пора починить",
    ],
)
async def test_ordinary_talk_is_left_alone(chat, text):
    await say(chat, text)
    assert chat.tg.of("DeleteMessage", "RestrictChatMember") == []
    with chat.db.session() as s:
        assert s.query(Penalty).count() == s.query(Report).count() == 0


async def test_doubt_goes_to_moderator(chat):
    await say(chat, "Ремонт холодильников в Маслянино, выезд")
    assert chat.tg.of("DeleteMessage") == []
    assert "Бот сомневается" in chat.screen(OWNER)


async def test_newcomer_links_removed_without_penalty(chat):
    with chat.db.session() as s:
        s.add(ChatMember(user_id=USER, verified=True))
    link = [MessageEntity(type="url", offset=0, length=19)]
    await say(chat, "https://example.com смотрите", entities=link)
    assert len(chat.tg.of("DeleteMessage")) == 1
    with chat.db.session() as s:
        assert s.query(Penalty).count() == 0
        s.get(ChatMember, USER).joined_at = now() - timedelta(days=2)
    await say(chat, "https://example.com смотрите", entities=link)
    assert len(chat.tg.of("DeleteMessage")) == 1


async def test_wrong_topic_is_a_hint_not_a_removal(chat):
    await say(chat, "Продам детскую коляску в хорошем состоянии, цена 3000 руб", thread="events")
    assert chat.tg.of("DeleteMessage") == []
    assert "Купи-продай" in chat.in_group()[-1].text
    n = len(chat.in_group())
    await say(chat, "Продам детские санки в хорошем состоянии, цена 500 руб", thread="events")
    assert len(chat.in_group()) == n  # не надоедаем


async def test_report_flow(chat):
    bad = Message(
        message_id=555,
        date=datetime.now(UTC),
        chat=Chat(id=GROUP, type="supergroup"),
        from_user=TgUser(id=66, is_bot=False, first_name="X"),
        text="гадость",
    )
    await say(chat, "/report")
    assert "Ответьте командой" in chat.tg.calls[-1].text
    await say(chat, "/report", reply_to_message=bad)
    await say(chat, "/report", reply_to_message=bad)
    await say(chat, "/report", user=51, reply_to_message=bad)
    cards = [c for c in chat.tg.of("SendMessage") if c.chat_id == OWNER]
    assert len(cards) == 1 and "гадость" in cards[0].text
    await chat.tap("Удалить и предупредить", OWNER)
    assert chat.tg.of("DeleteMessage")[-1].message_id == 555
    with chat.db.session() as s:
        assert chatguard.active_warnings(s, 66) == 1
        assert s.query(Report).filter_by(status="new").count() == 0
        rid = s.query(Report).first().id
    await chat.press(f"a:repdo:{rid}:warn", user=OWNER)
    assert "Уже обработано" in chat.toast()


async def test_newcomer_check(chat):
    await join(chat, 70)
    assert chat.tg.of("RestrictChatMember")[0].permissions.can_send_messages is False
    button = chat.in_group()[-1].reply_markup.inline_keyboard[0][0].callback_data
    await chat.press(button, user=71, chat=GROUP)
    assert "не для вас" in chat.toast()
    await chat.press(button, user=70, chat=GROUP)
    assert chat.tg.of("RestrictChatMember")[-1].permissions.can_send_messages is True
    with chat.db.session() as s:
        assert s.get(ChatMember, 70).verified


async def test_raid_alarm_once(chat):
    for uid in range(100, 115):
        await join(chat, uid)
    alarms = [c for c in chat.tg.of("SendMessage") if c.chat_id == OWNER and "Массовый заход" in c.text]
    assert len(alarms) == 1
    assert len(chat.tg.of("RestrictChatMember")) == 15
    assert len(chat.in_group()) == 9


async def test_failed_ban_is_reported(chat):
    chat.set(warns_to_ban=1)
    chat.tg.fail(
        "BanChatMember", TelegramBadRequest(BanChatMember(chat_id=GROUP, user_id=1), "not enough rights")
    )
    await say(chat, SPAM)
    assert "не сработало" in chat.screen(OWNER)
    with chat.db.session() as s:
        assert s.query(ActionLog).filter_by(action="chat.ban").count() == 0


async def test_other_groups_ignored(chat):
    await chat.send(SPAM, chat=-1009999)
    assert chat.tg.of("DeleteMessage") == []
