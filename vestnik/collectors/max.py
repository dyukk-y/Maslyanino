"""MAX: открытый канал без входа — `max.ru/<имя>/__data.json`, запасной путь — HTML-страница.

Имена полей сверены с живой страницей в декабре 2026, но нигде не описаны, поэтому каждое поле
ищется среди нескольких вариантов, а если обязательных полей нет — это LayoutChanged, а не «нет новостей».
"""

import logging
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from selectolax.lexbor import LexborHTMLParser

from vestnik.collectors.base import AccessDenied, LayoutChanged, Media, RawPost, SourceInfo, cursor_int
from vestnik.collectors.devalue import parse_data_json
from vestnik.collectors.http import Http
from vestnik.collectors.telegram import node_text

log = logging.getLogger(__name__)

ID = ("id", "messageId", "mid", "seq")
URL = ("url", "shareUrl", "permalink", "link")
TIME = ("time", "timestamp", "createdAt", "created_at", "createTime", "date")
EDITED = ("updateTime", "editedAt", "updatedAt", "updated_at", "editTime")
ATTACHES = ("attachment", "attaches", "attachments", "media")  # на живой странице — attachment, списком
FORWARD = ("isForwarded", "isForward", "forwarded", "forward", "forwardedFrom")
KINDS = {
    "photo": "photo",
    "image": "photo",
    "video": "video",
    "file": "doc",
    "audio": "audio",
    "poll": "poll",
    "share": "link",
}


# удалённый пост и чужое имя приходят с кодом 200, а ошибка лежит внутри
NOT_FOUND = re.compile(r'"type":"error","error":\{[^{}]*\},"status":404')


def _first(obj: dict, names: tuple[str, ...]) -> Any:
    return next((obj[n] for n in names if obj.get(n) not in (None, "")), None)


def _time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and not value.isdigit():
        try:
            return _time(datetime.fromisoformat(value))
        except ValueError:
            return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return datetime.fromtimestamp(number / 1000 if number > 1e11 else number, UTC)


def _walk(node: Any, seen: set[int]) -> Iterator[dict]:
    if not isinstance(node, dict | list) or id(node) in seen:
        return
    seen.add(id(node))
    if isinstance(node, dict):
        yield node
    for child in node.values() if isinstance(node, dict) else node:
        yield from _walk(child, seen)


def _is_message(obj: dict) -> bool:
    return "text" in obj and _time(_first(obj, TIME)) is not None and _first(obj, ID + ("url",)) is not None


def _media(obj: dict) -> list[Media]:
    out = []
    for a in _first(obj, ATTACHES) or []:
        if not isinstance(a, dict):
            continue
        kind = KINDS.get(str(_first(a, ("attachmentType", "_type", "type", "kind")) or "").lower())
        body = a.get("payload") if isinstance(a.get("payload"), dict) else a
        url = _first(body, ("url", "baseUrl", "src", "photoUrl")) or ""
        if kind:
            out.append(
                Media(
                    kind,
                    url if isinstance(url, str) else "",
                    str(_first(body, ("title", "name", "filename")) or ""),
                )
            )
    return out


def parse_message(obj: dict, name: str) -> RawPost:
    link = obj.get("link") if isinstance(obj.get("link"), dict) else {}
    forwarded = bool(_first(obj, FORWARD)) or str(link.get("type", "")).lower() == "forward"
    text = obj.get("text") or ""
    media = _media(obj)
    if forwarded:
        inner = next(
            (
                v
                for v in (link.get("message"), obj.get("forward"), obj.get("forwarded"))
                if isinstance(v, dict)
            ),
            {},
        )
        text = "\n\n".join(t for t in (text, inner.get("text") or "") if t)
        media += _media(inner)
    url = _first(obj, URL)
    url = url if isinstance(url, str) else ""
    if url.startswith("/"):
        url = f"https://max.ru{url}"
    post_id = url.rstrip("/").rpartition("/")[2] if f"max.ru/{name}/" in url else str(_first(obj, ID))
    return RawPost(
        platform="max",
        source_ext_id=name,
        ext_id=post_id,
        url=url or f"https://max.ru/{name}/{post_id}",
        published_at=_time(_first(obj, TIME)),
        edited_at=_time(_first(obj, EDITED)),
        text=text,
        links=re.findall(r"https?://\S+", text),
        media=media,
        is_repost=forwarded,
        is_pinned=bool(obj.get("isPinned") or obj.get("pinned")),
    )


def parse_channel(text: str, name: str) -> tuple[str, list[RawPost]]:
    """Название канала и видимые посты (их не больше 10)."""
    try:
        nodes = parse_data_json(text)
    except (ValueError, IndexError, TypeError) as e:
        raise LayoutChanged(f"MAX: формат данных изменился ({e})") from e
    objects = [o for n in nodes for o in _walk(n, set())]
    posts: dict[str, RawPost] = {}
    for o in objects:
        if _is_message(o):
            p = parse_message(o, name)
            posts.setdefault(p.ext_id, p)
    title = next((o["title"] for o in objects if isinstance(o.get("title"), str) and not _is_message(o)), "")
    if not posts and not title:
        raise LayoutChanged("MAX: на странице нет ни названия канала, ни постов")
    return title or name, sorted(posts.values(), key=lambda p: p.published_at)


def stamp(post: RawPost) -> int:
    return int(post.published_at.timestamp() * 1000)


def parse_html(html: str, name: str) -> tuple[str, list[RawPost]]:
    """Запасной путь: посты прямо из страницы. Видно только первое фото, правки не видны."""
    tree = LexborHTMLParser(html)
    title = tree.css_first('meta[property="og:title"]')
    posts = []
    for a in tree.css(f'a[href*="/{name}/"]'):
        stamp_node, url = a.css_first("time[datetime]"), a.attributes.get("href") or ""
        at = _time(stamp_node.attributes.get("datetime")) if stamp_node else None
        if at is None:
            continue
        body, image = a.css_first("p"), a.css_first("p img[src]")
        text = body.text(strip=True) if body else ""
        posts.append(
            RawPost(
                platform="max",
                source_ext_id=name,
                ext_id=url.rstrip("/").rpartition("/")[2],
                url=url if url.startswith("http") else f"https://max.ru{url}",
                published_at=at,
                text=text,
                links=re.findall(r"https?://\S+", text),
                media=[Media("photo", image.attributes.get("src") or "")] if image else [],
            )
        )
    if not posts:
        raise LayoutChanged("MAX: ни данные, ни страница канала не распознаны, похоже, изменилась вёрстка")
    return (title.attributes.get("content") if title else "") or name, sorted(posts, key=stamp)


def parse_post_html(html: str, name: str, post_id: str) -> RawPost | None:
    tree = LexborHTMLParser(html)
    card = tree.css_first(".card")
    if card and tree.css_first(".channel-posts") and not card.css_first("time, .paragraph, .photo"):
        return None  # вместо удалённого поста MAX молча показывает сам канал
    at = card.css_first("time[datetime]") if card else None
    if at is None:
        raise LayoutChanged("MAX: страница поста не распознана, похоже, изменилась вёрстка")
    text = "\n\n".join(node_text(p) for p in card.css("p.paragraph"))
    return RawPost(
        platform="max",
        source_ext_id=name,
        ext_id=post_id,
        url=f"https://max.ru/{name}/{post_id}",
        published_at=_time(at.attributes.get("datetime")),
        text=text,
        links=[a.attributes.get("href") or "" for a in card.css("p.paragraph a[href]")],
        media=[Media("photo", i.attributes.get("src") or "") for i in card.css("img.photo[src]")],
    )


class MaxCollector:
    """Курсор — время последнего поста в миллисекундах: номера постов в MAX не возрастают."""

    platform = "max"

    def __init__(self, http: Http, proxy: str = ""):
        self.http, self.proxy = http, proxy

    async def _channel(self, name: str) -> tuple[str, list[RawPost]]:
        missing = AccessDenied(f"MAX: канал {name} не найден или закрыт")
        resp = await self.http.request("GET", f"https://max.ru/{name}/__data.json", proxy=self.proxy)
        if resp.status_code == 404 or 300 <= resp.status_code < 400 or NOT_FOUND.search(resp.text):
            raise missing
        try:
            return parse_channel(resp.text, name)
        except LayoutChanged as err:
            log.warning("%s; читаю обычную страницу", err)
            page = await self.http.request("GET", f"https://max.ru/{name}", proxy=self.proxy)
            if page.status_code == 404:
                raise missing from None
            return parse_html(page.text, name)

    async def check(self, ext_id: str) -> SourceInfo:
        title, _ = await self._channel(ext_id)
        return SourceInfo("max", ext_id, f"https://max.ru/{ext_id}", title, "web")

    async def fetch_new(self, ext_id: str, cursor: str = "", limit: int = 20) -> list[RawPost]:
        _, posts = await self._channel(ext_id)
        fresh = [p for p in posts if stamp(p) > cursor_int(cursor)][-limit:]
        # на обычной странице тексты обрезаны многоточием: такой пост дочитываем целиком
        full = [await self.fetch_one(ext_id, p.ext_id) if p.text.endswith("…") else p for p in fresh]
        return [p for p in full if p]

    async def fetch_one(self, ext_id: str, post_id: str) -> RawPost | None:
        resp = await self.http.request(
            "GET", f"https://max.ru/{ext_id}/{post_id}/__data.json", proxy=self.proxy
        )
        if resp.status_code == 404 or NOT_FOUND.search(resp.text):
            return None
        try:
            _, posts = parse_channel(resp.text, ext_id)
        except LayoutChanged:
            page = await self.http.request("GET", f"https://max.ru/{ext_id}/{post_id}", proxy=self.proxy)
            return None if page.status_code == 404 else parse_post_html(page.text, ext_id, post_id)
        return next((p for p in posts if p.ext_id == post_id), None)
