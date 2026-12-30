import json
from urllib.parse import parse_qs

import httpx
import pytest

from vestnik.collectors.base import AccessDenied, CollectError, LayoutChanged, RateLimited
from vestnik.collectors.devalue import parse_data_json, unflatten
from vestnik.collectors.links import find_links, parse_link
from vestnik.collectors.max import MaxCollector
from vestnik.collectors.telegram import TelegramCollector
from vestnik.collectors.vk import VkCollector

T0 = 1_798_600_000


# --- ссылки ---


@pytest.mark.parametrize(
    "link,expected",
    [
        ("https://vk.com/public123", ("vk", "-123")),
        ("vk.com/Some_Group?w=wall-1_2", ("vk", "some_group")),
        ("https://vk.com/wall-77_15", ("vk", "-77")),
        ("https://t.me/s/Channel/12", ("tg", "channel")),
        ("@channel", ("tg", "channel")),
        ("https://max.ru/id123_biz", ("max", "id123_biz")),
        ("https://t.me/+AbCdEf", None),
        ("https://t.me/joinchat/xxx", None),
        ("https://vk.com/feed", None),
        ("просто текст", None),
        ("https://evil.example/t.me/x", None),
    ],
)
def test_parse_link(link, expected):
    assert parse_link(link) == expected


def test_find_links_unique():
    text = "Наш канал https://t.me/abcd, ещё раз t.me/abcd и vk.com/club5."
    assert find_links(text) == [("tg", "abcd"), ("vk", "-5")]


# --- ВК ---


def vk_item(i, **kw):
    return {"id": i, "owner_id": -5, "date": T0 + i, "text": f"пост {i}", **kw}


def vk(fake_http, responses):
    def handler(req):
        assert "access_token" not in str(req.url)  # ключ не должен светиться в адресе
        method = req.url.path.rpartition("/")[2]
        params = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
        r = responses[method]
        return httpx.Response(200, json=r(params) if callable(r) else r)

    return VkCollector(fake_http(handler), "key")


async def test_vk_pinned_is_not_new(fake_http):
    items = [vk_item(3, is_pinned=1), vk_item(12), vk_item(11), vk_item(10)]
    posts = await vk(fake_http, {"wall.get": {"response": {"items": items}}}).fetch_new("-5", "10")
    assert [p.ext_id for p in posts] == ["11", "12"]


async def test_vk_repost_ad_photo_markup(fake_http):
    item = vk_item(
        7,
        text="Смотрите [club9|Соседи]",
        marked_as_ads=1,
        copy_history=[{"id": 1, "owner_id": -9, "text": "оригинал"}],
        attachments=[
            {
                "type": "photo",
                "photo": {
                    "sizes": [{"width": 1, "height": 1, "url": "s"}, {"width": 9, "height": 9, "url": "b"}]
                },
            }
        ],
    )
    [p] = await vk(fake_http, {"wall.get": {"response": {"items": [item]}}}).fetch_new("-5")
    assert p.is_repost and p.is_ad
    assert p.text == "Смотрите Соседи\n\nоригинал"
    assert p.media[0].url == "b"
    assert p.repost_of == "https://vk.com/wall-9_1"
    assert "https://vk.com/club9" in p.links


@pytest.mark.parametrize(
    "code,word", [(5, "ключ"), (15, "закрыта"), (18, "удалена"), (27, "ключ сообщества")]
)
async def test_vk_errors(fake_http, code, word):
    c = vk(fake_http, {"wall.get": {"error": {"error_code": code, "error_msg": "x"}}})
    with pytest.raises(AccessDenied, match=word):
        await c.fetch_new("-5")


async def test_vk_rate_limit_and_missing_key(fake_http):
    c = vk(fake_http, {"wall.get": {"error": {"error_code": 29}}})
    with pytest.raises(RateLimited):
        await c.fetch_new("-5")
    with pytest.raises(AccessDenied, match="VK_SERVICE_KEY"):
        await VkCollector(c.http, "").fetch_new("-5")


async def test_vk_check_closed_and_person(fake_http):
    closed = {"response": {"groups": [{"id": 5, "name": "Г", "is_closed": 1}]}}
    with pytest.raises(AccessDenied, match="закрытое"):
        await vk(fake_http, {"groups.getById": closed}).check("-5")
    person = {"response": {"type": "user", "object_id": 1}}
    with pytest.raises(AccessDenied, match="личная"):
        await vk(fake_http, {"utils.resolveScreenName": person}).check("someone")


# --- Telegram ---


def tg_msg(i, text="Привет<br/>мир", extra="", cls=""):
    return (
        f'<div class="tgme_widget_message_wrap"><div class="tgme_widget_message {cls}" data-post="chan/{i}">{extra}'
        f'<div class="tgme_widget_message_text js-message_text">{text}</div>'
        f'<a class="tgme_widget_message_date"><time datetime="2026-12-30T0{i % 10}:00:00+00:00"></time></a></div></div>'
    )


def tg_page(*msgs):
    return (
        '<div class="tgme_channel_info_header_title"><span>Канал</span></div>'
        f'<section class="tgme_channel_history">{"".join(msgs)}</section>'
    )


async def test_tg_feed(fake_http):
    photo = '<a class="tgme_widget_message_photo_wrap" style="width:1px;background-image:url(\'https://cdn/x.jpg\')"></a>'
    fwd = '<div class="tgme_widget_message_forwarded_from"><a class="tgme_widget_message_forwarded_from_name" href="https://t.me/other/3">Д</a></div>'
    page = tg_page(tg_msg(1, cls="service_message"), tg_msg(2, extra=photo), tg_msg(3, extra=fwd))
    c = TelegramCollector(fake_http(lambda r: httpx.Response(200, text=page)))
    assert (await c.check("chan")).title == "Канал"
    posts = await c.fetch_new("chan")
    assert [p.ext_id for p in posts] == ["2", "3"]
    assert posts[0].text == "Привет\nмир" and posts[0].media[0].url == "https://cdn/x.jpg"
    assert posts[1].is_repost and posts[1].repost_of == "https://t.me/other/3"


async def test_tg_pages_back_to_cursor(fake_http):
    def handler(req):
        before = int(req.url.params.get("before", 10))
        return httpx.Response(200, text=tg_page(*(tg_msg(i) for i in range(max(before - 3, 1), before))))

    posts = await TelegramCollector(fake_http(handler)).fetch_new("chan", "2")
    assert [p.ext_id for p in posts] == ["3", "4", "5", "6", "7", "8", "9"]


async def test_tg_without_web_preview(fake_http):
    c = TelegramCollector(fake_http(lambda r: httpx.Response(302, headers={"location": "https://t.me/chan"})))
    with pytest.raises(AccessDenied, match="отключён веб-просмотр"):
        await c.check("chan")


@pytest.mark.parametrize(
    "html",
    [
        "<html></html>",
        tg_page('<div class="tgme_widget_message_wrap"><div class="new_name"></div></div>'),
        tg_page('<div class="tgme_widget_message" data-post="chan/1"></div>'),
    ],
)
async def test_tg_layout_changed(fake_http, html):
    with pytest.raises(LayoutChanged):
        await TelegramCollector(fake_http(lambda r: httpx.Response(200, text=html))).fetch_new("chan")


# --- MAX ---


def flatten(value):
    """Обратная упаковка для тестов: объект → массив с номерами."""
    out = []

    def put(v):
        i = len(out)
        out.append(None)
        if isinstance(v, dict):
            out[i] = {k: put(x) for k, x in v.items()}
        elif isinstance(v, list):
            out[i] = [put(x) for x in v]
        else:
            out[i] = v
        return i

    put(value)
    return out


def max_page(data):
    return json.dumps(
        {"type": "data", "nodes": [None, {"type": "skip"}, {"type": "data", "data": flatten(data)}]}
    )


def test_unflatten_special_and_cycle():
    assert unflatten([{"a": 1, "b": -1, "d": 2, "l": 3}, "x", ["Date", "2026-12-30T00:00:00.000Z"], [1, 1]])[
        "l"
    ] == ["x", "x"]
    loop = unflatten([{"self": 0}])
    assert loop["self"] is loop
    with pytest.raises(ValueError):
        unflatten([])


@pytest.mark.parametrize("bad", ["", "<html>", "{}", '{"nodes": 5}', "[]"])
def test_data_json_rejects_foreign_format(bad):
    with pytest.raises(ValueError):
        parse_data_json(bad)


async def test_max_channel(fake_http):
    data = {
        "channel": {"title": "Канал МАХ"},
        "messages": [
            {
                "id": "b",
                "text": "второй",
                "time": (T0 + 60) * 1000,
                "attaches": [{"_type": "PHOTO", "baseUrl": "https://i/1"}],
            },
            {
                "id": "a",
                "text": "первый",
                "time": T0 * 1000,
                "link": {"type": "FORWARD", "message": {"text": "внутри"}},
            },
        ],
    }
    c = MaxCollector(fake_http(lambda r: httpx.Response(200, text=max_page(data))))
    assert (await c.check("chan")).title == "Канал МАХ"
    posts = await c.fetch_new("chan")
    assert [p.ext_id for p in posts] == ["a", "b"]
    assert posts[0].is_repost and posts[0].text == "первый\n\nвнутри"
    assert posts[1].media[0].kind == "photo" and posts[1].url == "https://max.ru/chan/b"
    assert [p.ext_id for p in await c.fetch_new("chan", str(T0 * 1000))] == ["b"]


async def test_max_format_changed(fake_http):
    for body in ("<html></html>", max_page({"foo": "bar"})):
        with pytest.raises(LayoutChanged):
            await MaxCollector(fake_http(lambda r, b=body: httpx.Response(200, text=b))).check("chan")


def live_page(*posts):
    """Настоящая форма ответа max.ru, декабрь 2026."""
    channel = {"title": "Администрация", "participantsCount": 637, "channelId": 1, "isVerified": False}
    return max_page({"linkInfo": {"channel": channel, "posts": list(posts)}, "isBot": True})


def live_post(post_id, text, minute, kinds=()):
    at = f"2026-12-30T10:{minute:02}:26.947Z"
    return {
        "id": 117874708116087470 + minute,
        "link": f"https://max.ru/chan/{post_id}",
        "createdAt": at,
        "updatedAt": at,
        "text": text,
        "markup": [],
        "attachment": [
            {"id": "x", "attachmentType": k, "url": "https://i.oneme.ru/i?r=1", "width": 5} for k in kinds
        ],
        "isForward": False,
    }


MAX_404 = '{"type":"data","nodes":[null,{"type":"error","error":{"message":"Not found"},"status":404},null]}'
MAX_LIST = """<html><head><meta property="og:title" content="Администрация"></head><body>
<section class="channel-posts"><ul>
<li><a class="channel-post" href="https://max.ru/chan/bbb"><p><img src="https://i.oneme.ru/2"><span>Начало длинного…</span></p>
<time datetime="2026-12-30T13:08:26+03:00">30 декабря</time></a></li>
<li><a class="channel-post" href="https://max.ru/chan/aaa"><p><span>Короткий</span></p>
<time datetime="2026-12-29T13:08:26+03:00">29 декабря</time></a></li></ul></section></body></html>"""
MAX_POST = """<html><body><div class="card"><a href="max://max.ru/chan/bbb">Перейти</a>
<time datetime="2026-12-30T13:08:26+03:00">30 декабря</time>
<p class="paragraph">Начало длинного поста</p><p class="paragraph">и его<br>конец</p>
<img class="photo" src="https://i.oneme.ru/2"><img class="photo" src="https://i.oneme.ru/3"></div>
<section class="channel-posts"></section></body></html>"""
MAX_GONE = """<html><body><div class="card"><a href="max://max.ru/chan/ccc">Перейти</a></div>
<section class="channel-posts"></section></body></html>"""


async def test_max_live_shape(fake_http):
    page = live_page(
        live_post("bbb", "второй", 9, ["PHOTO", "PHOTO"]), live_post("aaa", "первый", 1, ["VIDEO"])
    )
    c = MaxCollector(fake_http(lambda r: httpx.Response(200, text=page)))
    first, second = await c.fetch_new("chan")
    assert (first.ext_id, second.ext_id, second.url) == ("aaa", "bbb", "https://max.ru/chan/bbb")
    assert [m.kind for m in first.media + second.media] == ["video", "photo", "photo"]
    # удалённый пост: MAX отвечает кодом 200 и страницей канала
    assert await c.fetch_one("chan", "ccc") is None


async def test_max_missing_channel_answers_200(fake_http):
    c = MaxCollector(fake_http(lambda r: httpx.Response(200, text=MAX_404)))
    with pytest.raises(AccessDenied):
        await c.check("chan")
    assert await c.fetch_one("chan", "aaa") is None


async def test_max_falls_back_to_plain_page(fake_http):
    pages = {"/chan": MAX_LIST, "/chan/bbb": MAX_POST, "/chan/ccc": MAX_GONE}

    def handler(req):
        return httpx.Response(200, text=pages.get(req.url.path, "формат сменился"))

    c = MaxCollector(fake_http(handler))
    short, long = await c.fetch_new("chan")
    assert (short.ext_id, short.text) == ("aaa", "Короткий")
    # на странице канала текст обрезан, поэтому пост дочитан целиком
    assert long.text == "Начало длинного поста\n\nи его\nконец" and len(long.media) == 2
    assert await c.fetch_one("chan", "ccc") is None


async def test_telegram_first_page_of_small_channel(fake_http):
    """Листаем к началу маленького канала: пустая страница — это конец, а не сломанная вёрстка."""
    head = '<div class="tgme_channel_info_header_title"><span>Новости</span></div><section class="tgme_channel_history">'
    post = (
        '<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="news/7">'
        '<div class="tgme_widget_message_text">Привет</div><a class="tgme_widget_message_date">'
        '<time datetime="2026-12-30T10:00:00+00:00"></time></a></div></div>'
    )
    empty = (
        '<div class="tgme_widget_message_wrap"><div class="tme_no_messages_found">No posts found</div></div>'
    )

    def handler(req):
        return httpx.Response(200, text=head + (empty if "before" in req.url.params else post) + "</section>")

    posts = await TelegramCollector(fake_http(handler)).fetch_new("news")
    assert [p.ext_id for p in posts] == ["7"]


# --- сеть ---


async def test_http_retries_then_reports(fake_http):
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(502)

    with pytest.raises(CollectError, match="502"):
        await fake_http(handler).request("GET", "https://x.test/")
    assert len(calls) == 3
