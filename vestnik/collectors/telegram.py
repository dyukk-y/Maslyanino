"""Telegram: открытые каналы через веб-версию t.me/s/<имя>."""

import re
from datetime import datetime

from selectolax.lexbor import LexborHTMLParser, LexborNode

from vestnik.collectors.base import (
    AccessDenied,
    CollectError,
    LayoutChanged,
    Media,
    RawPost,
    SourceInfo,
    cursor_int,
)
from vestnik.collectors.http import Http

BG = re.compile(r"background-image:\s*url\(['\"]?([^'\")]+)")


def node_text(node: LexborNode) -> str:
    """Текст с переносами строк: <br> и блоки не должны склеивать слова."""
    out: list[str] = []

    def walk(n):
        child = n.child
        while child is not None:
            if child.tag == "-text":
                out.append(child.text_content or "")
            elif child.tag == "br":
                out.append("\n")
            else:
                walk(child)
                if child.tag in ("p", "div", "blockquote", "pre", "li"):
                    out.append("\n")
            child = child.next

    walk(node)
    return "".join(out).replace("\xa0", " ").strip()


def _abs(url: str) -> str:
    return f"https:{url}" if url.startswith("//") else url


def parse_message(msg: LexborNode, name: str) -> RawPost | None:
    """None — служебное сообщение («канал создан», «закреплено»)."""
    if "service_message" in (msg.attributes.get("class") or ""):
        return None
    post_id = (msg.attributes.get("data-post") or "").rpartition("/")[2]
    stamp = msg.css_first(".tgme_widget_message_date time[datetime]") or msg.css_first("time[datetime]")
    if not post_id.isdigit() or stamp is None:
        raise LayoutChanged("Telegram: у сообщения нет номера или времени, похоже, изменилась вёрстка")
    # в ответе на сообщение тоже есть .js-message_text, берём только сам пост
    texts = [n for n in msg.css(".tgme_widget_message_text") if not _inside(n, "tgme_widget_message_reply")]
    text = "\n".join(node_text(n) for n in texts)
    links = [a.attributes.get("href") or "" for n in texts for a in n.css("a[href]")]

    media = []
    for a in msg.css("a.tgme_widget_message_photo_wrap"):
        if m := BG.search(a.attributes.get("style") or ""):
            media.append(Media("photo", _abs(m[1])))
    media += [
        Media("video")
        for _ in msg.css(".tgme_widget_message_video_player, .tgme_widget_message_roundvideo_player")
    ]
    media += [Media("doc", title=n.text(strip=True)) for n in msg.css(".tgme_widget_message_document_title")]
    media += [Media("poll", title=n.text(strip=True)) for n in msg.css(".tgme_widget_message_poll_question")]
    media += [Media("audio") for _ in msg.css(".tgme_widget_message_voice_player")]

    forwarded = msg.css_first(".tgme_widget_message_forwarded_from")
    origin = msg.css_first("a.tgme_widget_message_forwarded_from_name")
    return RawPost(
        platform="tg",
        source_ext_id=name,
        ext_id=post_id,
        url=f"https://t.me/{name}/{post_id}",
        published_at=datetime.fromisoformat(stamp.attributes["datetime"]),
        text=text,
        links=[x for x in links if x.startswith("http")],
        media=media,
        is_repost=forwarded is not None,
        repost_of=(origin.attributes.get("href") or "") if origin is not None else "",
    )


def _inside(node: LexborNode, cls: str) -> bool:
    parent = node.parent
    while parent is not None and parent.tag != "-undef":
        if cls in ((parent.attributes or {}).get("class") or "").split():
            return True
        parent = parent.parent
    return False


def parse_feed(html: str, name: str) -> tuple[str, list[RawPost]]:
    """Название канала и посты со страницы t.me/s/<имя>."""
    tree = LexborHTMLParser(html)
    title = tree.css_first(".tgme_channel_info_header_title")
    if title is None:
        if tree.css_first(".tgme_page") is not None:
            raise AccessDenied(NO_PREVIEW)
        raise LayoutChanged("Telegram: на странице нет ленты канала, похоже, изменилась вёрстка")
    nodes = tree.css(".tgme_widget_message[data-post]")
    if not nodes and tree.css_first(".tme_no_messages_found") is not None:
        return title.text(strip=True), []  # долистали до начала канала
    if not nodes and tree.css_first(".tgme_channel_history .tgme_widget_message_wrap") is not None:
        raise LayoutChanged("Telegram: лента есть, но сообщения не распознаны, похоже, изменилась вёрстка")
    posts = [p for p in (parse_message(n, name) for n in nodes) if p]
    return title.text(strip=True), posts


NO_PREVIEW = (
    "Telegram: у канала отключён веб-просмотр, без входа его не прочитать. "
    "Попросите владельца включить предпросмотр или добавить бота в канал админом"
)


class TelegramCollector:
    platform = "tg"

    def __init__(self, http: Http, proxy: str = ""):
        self.http, self.proxy = http, proxy

    async def _feed(self, name: str, before: int = 0) -> tuple[str, list[RawPost]]:
        params = {"before": before} if before else None
        resp = await self.http.request("GET", f"https://t.me/s/{name}", params=params, proxy=self.proxy)
        if resp.status_code == 404:
            raise AccessDenied(f"Telegram: канал @{name} не найден")
        if 300 <= resp.status_code < 400:
            raise AccessDenied(NO_PREVIEW)
        return parse_feed(resp.text, name)

    async def check(self, ext_id: str) -> SourceInfo:
        title, _ = await self._feed(ext_id)
        return SourceInfo("tg", ext_id, f"https://t.me/{ext_id}", title, "web")

    async def fetch_new(self, ext_id: str, cursor: str = "", limit: int = 20) -> list[RawPost]:
        last, before, fresh = cursor_int(cursor), 0, {}
        for _ in range(10):
            _, page = await self._feed(ext_id, before)
            if not page:
                break
            for p in page:
                if int(p.ext_id) > last:
                    fresh[int(p.ext_id)] = p
            oldest = min(int(p.ext_id) for p in page)
            if oldest <= last + 1 or oldest == before or (not last and len(fresh) >= limit):
                break
            before = oldest
        posts = [fresh[k] for k in sorted(fresh)]
        return posts if last else posts[-limit:]

    async def fetch_one(self, ext_id: str, post_id: str) -> RawPost | None:
        resp = await self.http.request(
            "GET", f"https://t.me/{ext_id}/{post_id}", params={"embed": "1", "mode": "tme"}, proxy=self.proxy
        )
        tree = LexborHTMLParser(resp.text)
        if tree.css_first(".tgme_widget_message_error") is not None:
            return None
        node = tree.css_first(".tgme_widget_message[data-post]")
        if node is None:
            raise CollectError("Telegram: страница поста не распознана")
        return parse_message(node, ext_id)
