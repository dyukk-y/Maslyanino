import re

import pytest
from helpers import add_source, raw, setup

from vestnik.db.models import Post, PostStatus, Source, Topic
from vestnik.pipeline.engine import Decision
from vestnik.publisher.render import CAPTION_LIMIT, MESSAGE_LIMIT, Mark, compose, render, utf16, visible
from vestnik.services import intake
from vestnik.services.topics import by_key, create_own, is_single, marks_for

VK = Mark("vk", "Группа", "https://vk.com/wall-1_2")
MAX = Mark("max", "Канал", "https://max.ru/a/1")
TG = Mark("tg", "Лента", "https://t.me/a/1")


def test_mark_is_last_line_and_has_no_extra_words():
    html = render("Заголовок", "Суть.", [VK])
    assert html == '<b>Заголовок</b>\n\nСуть.\n\n<i>ВК · <a href="https://vk.com/wall-1_2">Группа</a></i>'
    assert render("Заголовок", "Суть.", []) == "<b>Заголовок</b>\n\nСуть."


def test_no_more_than_two_sources():
    html = render("З", "С", [VK, MAX, TG])
    assert "ВК · " in html and ", MAX · " in html and "Telegram" not in html


@pytest.mark.parametrize("with_media,limit", [(True, CAPTION_LIMIT), (False, MESSAGE_LIMIT)])
@pytest.mark.parametrize(
    "unit", ["слово ", "😀😀😀 ", "Дорога закрыта до утра. ", "без_пробелов", "<b>&amp; "]
)
def test_long_text_never_cuts_the_mark(with_media, limit, unit):
    html = render(*compose("Заголовок поста\n" + unit * 3000, full=True), [VK, MAX], with_media)
    assert visible(html) <= limit
    assert html.endswith('<a href="https://max.ru/a/1">Канал</a></i>')
    assert html.startswith("<b>Заголовок поста</b>")


def test_html_and_emoji_are_escaped():
    html = render(
        "Цена <100 & торг", '<script>alert("x")</script> 😀', [Mark("vk", "A<b>&", 'https://vk.com/"x')]
    )
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert 'href="https://vk.com/&quot;x"' in html and "A&lt;b&gt;&amp;" in html
    assert visible(render("😀", "", [])) == 2 == utf16("😀")


def test_compose_adds_nothing():
    text = "Завтра, 31 декабря, с 10:00 до 16:00 в посёлке Маслянино не будет электричества по улицам Ленина и Садовая. Причина — ремонт."
    title, body = compose(text)
    joined = f"{title} {body}".replace("…", "").lower()
    assert set(re.findall(r"[\w:]+", joined)) <= set(re.findall(r"[\w:]+", text.lower()))


def test_title_does_not_break_a_date():
    title, body = compose(
        "Ряд клиентских служб регионального Отделения СФР проведут прием граждан во вторник, 5 января. Публикуем график."
    )
    assert title.endswith("во вторник, 5 января") and body == "Публикуем график."


def test_long_post_is_shortened_with_facts():
    filler = "Сотрудники долго готовились к этому дню и очень старались. " * 15
    title, body = compose(
        "Концерт в Доме культуры\nПриглашаем всех. " + filler + "Начало 5 января в 18:00, вход свободный."
    )
    assert title == "Концерт в Доме культуры"
    assert "5 января в 18:00" in body and len(body) <= 700


def test_topic_kind_switches_by_itself(db):
    sid = setup(db)
    with db.session() as s:
        own = create_own(s, "Школа")
        src = s.get(Source, sid)
        src.topic = own
        s.flush()
        post = intake.save(
            s,
            raw("текст"),
            src,
            Decision("ok", text="Новость школы. Подробности.", topic=own.key),
            archive=False,
        )
        assert is_single(s, own) and marks_for(s, post) == []

        second = s.get(Source, add_source(s, "max", "chan", "Канал"))
        second.topic = own
        s.flush()
        assert not is_single(s, own) and [m.title for m in marks_for(s, post)] == ["Группа"]

        own.kind = "single"  # владелец переключил вручную
        assert marks_for(s, post) == []
        own.kind = "mixed"
        assert marks_for(s, post)

        # один закреплённый источник не делает сборную тему темой одного сообщества
        second.topic = by_key(s, "events")
        s.flush()
        assert not is_single(s, by_key(s, "events"))


def test_resident_post_has_no_mark(db):
    setup(db)
    with db.session() as s:
        post = intake.save(
            s, raw("x", platform="bot"), None, Decision("ok", text="Новость", topic="news"), archive=False
        )
        assert marks_for(s, post) == []


async def test_same_post_on_three_platforms(db):
    vk_id = setup(db)
    with db.session() as s:
        tg_id, max_id = add_source(s, "tg", "chan", "Лента"), add_source(s, "max", "chan", "Канал")
    text = "Администрация Маслянинского округа сообщает: завершён ремонт моста через Бердь, движение открыто для всех"
    await intake.take(db, vk_id, [raw(text)], False)
    await intake.take(
        db, tg_id, [raw("❗️ " + text + "\n\nПодписывайтесь на канал", platform="tg", source="chan")], False
    )
    await intake.take(db, max_id, [raw(text + " #новости", platform="max", source="chan")], False)
    with db.session() as s:
        posts = s.query(Post).order_by(Post.id).all()
        assert [p.status for p in posts] == [PostStatus.QUEUED, PostStatus.DUPLICATE, PostStatus.DUPLICATE]
        assert [m.platform for m in marks_for(s, posts[0])] == ["vk", "tg", "max"]


async def test_first_import_does_not_dump_archive(db):
    sid = setup(db, onboarded=False)
    streets = ["Ленина", "Садовой", "Партизанской", "Коммунистической", "Больничной", "Зелёной"]
    posts = [
        raw(f"Администрация Маслянинского округа: ремонт дороги на улице {x} завершён", hours_ago=i + 1)
        for i, x in enumerate(streets)
    ]
    posts.append(
        raw("Администрация Маслянинского округа сообщает о давнем событии, итоги года", hours_ago=24 * 30)
    )
    await intake.take(db, sid, posts, first_time=True)
    with db.session() as s:
        by_status = [p.status for p in s.query(Post)]
        assert by_status.count(PostStatus.QUEUED) <= 3 and PostStatus.ARCHIVED in by_status
        assert s.query(Topic).count() == 12
