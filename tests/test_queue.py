from datetime import datetime, timedelta

import pytest
from helpers import raw, setup

from vestnik.config import TZ
from vestnik.db.models import LearnedPhrase, Post, PostStatus, Publication, PubState, Role, User, now
from vestnik.services import decisions, intake, queue, roles, search, settings
from vestnik.services.topics import by_key

DAY = datetime(2026, 12, 30, 12, 0, tzinfo=TZ)
NIGHT = datetime(2026, 12, 30, 2, 0, tzinfo=TZ)
NEWS = "Администрация Маслянинского округа сообщает: завершён ремонт моста через Бердь"
STORM = "Штормовое предупреждение: в Маслянинском округе ожидается усиление ветра до 25 м/с"


async def feed(db, sid, *texts):
    return [(await intake.take(db, sid, [raw(t)], False))[0] for t in texts]


async def test_claim_only_once_and_crash_is_not_repeated(db):
    sid = setup(db)
    await feed(db, sid, NEWS)
    with db.session() as s:
        pub = queue.next_to_send(s, DAY + timedelta(days=1))
        pid = pub.id
        assert queue.claim(s, pid) and not queue.claim(s, pid)
    with db.session() as s:  # упали посреди отправки и запустились снова
        assert queue.recover(s) == [pid]
    with db.session() as s:
        assert queue.next_to_send(s, DAY + timedelta(days=1)) is None
        assert s.get(Publication, pid).state == PubState.UNCERTAIN
        assert not queue.enqueue(s, s.get(Publication, pid).post)
        assert queue.resolve_uncertain(s, pid, was_sent=True)
        assert not queue.resolve_uncertain(s, pid, was_sent=False)


async def test_night_only_urgent_and_interval(db):
    sid = setup(db)
    a, b = await feed(db, sid, NEWS, STORM)
    later = timedelta(days=1)
    with db.session() as s:
        assert queue.next_to_send(s, NIGHT + later).post_id == b
        s.query(Publication).filter_by(post_id=b).update({"state": PubState.SENT, "sent_at": now()})
    with db.session() as s:
        assert queue.next_to_send(s, NIGHT + later) is None
        assert queue.next_to_send(s, DAY + later).post_id == a


@pytest.mark.parametrize("hour,night", [(22, False), (23, True), (3, True), (6, True), (7, False)])
def test_night_hours(hour, night):
    assert queue.is_night(datetime(2026, 12, 30, hour, tzinfo=TZ), 23, 7) is night


async def test_stop_and_dry_run_block_everything(db):
    sid = setup(db)
    await feed(db, sid, STORM)
    for key, value in (("stopped", True), ("mode", "dry_run")):
        with db.session() as s:
            settings.put(s, key, value)
            assert queue.next_to_send(s, DAY + timedelta(days=1)) is None
            settings.put(s, "stopped", False)


async def test_modes(db):
    sid = setup(db, "dry_run")
    [a] = await feed(db, sid, NEWS)
    with db.session() as s:
        assert s.get(Post, a).status == PostStatus.PREVIEW
        with pytest.raises(decisions.NotAllowed):
            decisions.approve(s, a, 1)
        settings.put(s, "mode", "review")
    [b] = await feed(db, sid, STORM)
    with db.session() as s:
        assert s.get(Post, b).status == PostStatus.REVIEW
        assert s.query(Publication).count() == 0


async def test_two_moderators_one_card(db):
    sid = setup(db, "review")
    [a] = await feed(db, sid, NEWS)
    with db.session() as s:
        decisions.approve(s, a, by=1)
    for action in (decisions.approve, decisions.reject, decisions.mark_ad):
        with db.session() as s, pytest.raises(decisions.AlreadyDecided):
            action(s, a, by=2)
    with db.session() as s:
        assert s.query(Publication).count() == 1 and s.get(Post, a).decided_by == 1


async def test_ad_buttons_teach_and_return(db):
    sid = setup(db, "review")
    ids = await feed(
        db, sid, "Свежий мёд с пасеки в Маслянино, вкусный", "Такси Маслянино круглосуточно, межгород"
    )
    with db.session() as s:
        decisions.mark_ad(s, ids[0], 1)
        assert s.query(LearnedPhrase).filter(LearnedPhrase.ad > 0).count() > 0
        assert s.get(Post, ids[1]).status == PostStatus.REJECTED
        assert decisions.bring_back(s, ids[1], 1).status == PostStatus.REVIEW
    [again] = await feed(db, sid, "Свежий мёд с пасеки в Маслянино, вкусный!")
    with db.session() as s:
        assert s.get(Post, again).status == PostStatus.REJECTED


async def test_forbidden_leaves_no_text(db):
    sid = setup(db)
    [a] = await feed(db, sid, "Расскажите про Катю Иванову из 9 класса")
    with db.session() as s:
        p = s.get(Post, a)
        assert p.status == PostStatus.FORBIDDEN and p.text_hash
        assert not any((p.raw_text, p.title, p.body, p.norm_text, p.url, p.media))
        with pytest.raises(decisions.AlreadyDecided):
            decisions.bring_back(s, a, 1)


async def test_edit_cannot_smuggle_forbidden(db):
    sid = setup(db, "review")
    [a] = await feed(db, sid, NEWS)
    with db.session() as s:
        with pytest.raises(decisions.NotAllowed):
            decisions.edit_text(s, a, "Расскажите про Катю Иванову", 1)
        assert decisions.edit_text(s, a, "Мост открыт\nДвижение без ограничений.", 1).title == "Мост открыт"
        assert decisions.set_topic(s, a, by_key(s, "urgent").id, 1).urgent
        with pytest.raises(decisions.NotAllowed):
            decisions.set_topic(s, a, by_key(s, "talk").id, 1)


def test_roles(db):
    owner = 1
    with db.session() as s:
        s.add_all(
            [
                User(id=2, role=Role.ADMIN),
                User(id=3, role=Role.MODERATOR),
                User(id=4, role=Role.EDITOR),
                User(id=5, role=Role.OWNER),
            ]
        )
        s.flush()
        assert roles.can(s, 1, owner, "mode") and not roles.can(s, 2, owner, "mode")
        assert roles.can(s, 3, owner, "posts.decide") and not roles.can(s, 4, owner, "posts.decide")
        assert not roles.can(s, 5, owner, "stop")  # «владелец» в базе прав не даёт
        assert not roles.can(s, 99, owner, "posts.view")
        with pytest.raises(roles.Forbidden):
            roles.set_role(s, 2, owner, 3, Role.ADMIN)
        with pytest.raises(ValueError):
            roles.set_role(s, 1, owner, 3, Role.OWNER)
        assert set(roles.staff(s, owner, "posts.decide")) == {1, 2, 3}


async def test_search_word_forms(db):
    sid = setup(db)
    [a] = await feed(db, sid, "Продаётся корова в Маслянино, молодая, цена договорная")
    with db.session() as s:
        p = s.get(Post, a)
        p.status = PostStatus.PUBLISHED
        search.index(s, p)
        assert [x.id for x in search.find(s, "коровы")] == [a]
        assert [x.id for x in search.find(s, "купить корову")] == [a]
        assert search.find(s, 'трактор" OR *') == [] and search.find(s, "  ") == []
