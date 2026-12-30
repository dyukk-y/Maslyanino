"""MAX: открытый канал без входа — `max.ru/<имя>/__data.json`, запасной путь — HTML-страница.

Имена полей на странице нигде не описаны, поэтому каждое поле ищется среди нескольких вариантов,
а если обязательных полей нет — это LayoutChanged, а не «нет новостей».
"""

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from selectolax.lexbor import LexborHTMLParser

from vestnik.collectors.base import AccessDenied, LayoutChanged, Media, RawPost, SourceInfo, cursor_int
from vestnik.collectors.devalue import parse_data_json
from vestnik.collectors.http import Http

ID = ("id", "messageId", "mid", "seq")
URL = ("url", "shareUrl", "permalink", "link")
TIME = ("time", "timestamp", "createdAt", "created_at", "createTime", "date")
EDITED = ("updateTime", "editedAt", "updatedAt", "updated_at", "editTime")
ATTACHES = ("attaches", "attachments", "media")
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
        kind = KINDS.get(str(a.get("_type") or a.get("type") or a.get("kind") or "").lower())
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


class MaxCollector:
    """Курсор — время последнего поста в миллисекундах: номера постов в MAX не возрастают."""

    platform = "max"

    def __init__(self, http: Http, proxy: str = ""):
        self.http, self.proxy = http, proxy

    async def _channel(self, name: str) -> tuple[str, list[RawPost]]:
        resp = await self.http.request("GET", f"https://max.ru/{name}/__data.json", proxy=self.proxy)
        if resp.status_code == 404 or 300 <= resp.status_code < 400:
            raise AccessDenied(f"MAX: канал {name} не найден или закрыт")
        return parse_channel(resp.text, name)

    async def check(self, ext_id: str) -> SourceInfo:
        title, _ = await self._channel(ext_id)
        return SourceInfo("max", ext_id, f"https://max.ru/{ext_id}", title, "web")

    async def fetch_new(self, ext_id: str, cursor: str = "", limit: int = 20) -> list[RawPost]:
        _, posts = await self._channel(ext_id)
        return [p for p in posts if stamp(p) > cursor_int(cursor)][-limit:]

    async def fetch_one(self, ext_id: str, post_id: str) -> RawPost | None:
        resp = await self.http.request(
            "GET", f"https://max.ru/{ext_id}/{post_id}/__data.json", proxy=self.proxy
        )
        if resp.status_code == 404:
            return None
        _, posts = parse_channel(resp.text, ext_id)
        return next((p for p in posts if p.ext_id == post_id), None)


def parse_html(html: str, name: str) -> str:
    """Запасной путь: из HTML берём хотя бы название, чтобы отличить живой канал от удалённого."""
    node = LexborHTMLParser(html).css_first('meta[property="og:title"]')
    return (node.attributes.get("content") or name) if node is not None else ""
