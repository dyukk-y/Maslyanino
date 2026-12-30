"""ВК: официальный API, wall.get с сервисным ключом приложения."""

import re
from datetime import UTC, datetime

from vestnik.collectors.base import (
    AccessDenied,
    CollectError,
    LayoutChanged,
    Media,
    RateLimited,
    RawPost,
    SourceInfo,
    cursor_int,
)
from vestnik.collectors.http import Http

API = "https://api.vk.com/method/"

DENIED = {
    5: "неверный или просроченный ключ ВК. Нужен сервисный ключ приложения (VK_SERVICE_KEY)",
    15: "стена закрыта настройками сообщества",
    18: "страница удалена или заблокирована",
    19: "содержимое недоступно",
    27: "это ключ сообщества, а нужен сервисный ключ приложения",
    28: "ключ приложения неверный: проверьте VK_SERVICE_KEY",
    30: "профиль закрыт",
    100: "сообщество не найдено",
    113: "сообщество не найдено",
    125: "сообщество не найдено",
    203: "нет доступа к сообществу",
}
RATE = {6, 9, 29}
# [club123|Название] и [https://ссылка|Текст]
MARKUP = re.compile(r"\[(?P<target>(?:club|public|event|id)\d+|https?://[^|\]\s]+)\|(?P<label>[^\]]*)\]")


def plain_text(text: str) -> tuple[str, list[str]]:
    """Раскрывает вики-разметку ВК, ссылки отдаёт отдельно."""
    links = []

    def repl(m: re.Match) -> str:
        target = m["target"]
        links.append(target if target.startswith("http") else f"https://vk.com/{target}")
        return m["label"]

    return MARKUP.sub(repl, text), links


def _best_photo(photo: dict) -> str:
    sizes = [s for s in photo.get("sizes", []) if s.get("url")]
    if not sizes:
        return photo.get("orig_photo", {}).get("url", "")
    return max(sizes, key=lambda s: (s.get("width", 0) * s.get("height", 0), s["url"]))["url"]


def _media(attachments: list[dict]) -> list[Media]:
    out = []
    for a in attachments or []:
        kind = a.get("type", "")
        body = a.get(kind) or {}
        if kind in ("photo", "posted_photo"):
            if url := _best_photo(body):
                out.append(Media("photo", url))
        elif kind in ("video", "short_video"):
            out.append(Media("video", title=body.get("title", "")))
        elif kind == "doc":
            out.append(Media("doc", body.get("url", ""), body.get("title", "")))
        elif kind == "link":
            out.append(Media("link", body.get("url", ""), body.get("title", "")))
        elif kind == "poll":
            out.append(Media("poll", title=body.get("question", "")))
        elif kind in ("audio", "podcast"):
            out.append(Media("audio"))
        elif kind in ("market", "market_album"):
            out.append(Media("market", title=body.get("title", "")))
    return out


def parse_item(item: dict, source_ext_id: str) -> RawPost:
    try:
        owner, post_id, date = item["owner_id"], item["id"], item["date"]
    except KeyError as e:
        raise LayoutChanged(f"ВК: в записи нет поля {e}") from e
    text, links = plain_text(item.get("text") or "")
    media = _media(item.get("attachments"))
    history = item.get("copy_history") or []
    repost_of = ""
    if history:
        origin = history[0]
        inner, inner_links = plain_text(origin.get("text") or "")
        text = "\n\n".join(t for t in (text.strip(), inner.strip()) if t)
        links += inner_links
        media += _media(origin.get("attachments"))
        repost_of = f"https://vk.com/wall{origin.get('owner_id')}_{origin.get('id')}"
    elif link := (item.get("copyright") or {}).get("link"):
        repost_of = link
    edited = item.get("edited")
    return RawPost(
        platform="vk",
        source_ext_id=source_ext_id,
        ext_id=str(post_id),
        url=f"https://vk.com/wall{owner}_{post_id}",
        published_at=datetime.fromtimestamp(date, UTC),
        edited_at=datetime.fromtimestamp(edited, UTC) if edited else None,
        text=text,
        links=links + [m.url for m in media if m.kind == "link" and m.url],
        media=media,
        is_ad=bool(item.get("marked_as_ads")),
        is_repost=bool(history),
        is_pinned=bool(item.get("is_pinned")),
        repost_of=repost_of,
    )


class VkCollector:
    platform = "vk"

    def __init__(self, http: Http, key: str, version: str = "5.199", proxy: str = ""):
        self.http, self.key, self.version, self.proxy = http, key, version, proxy

    async def _call(self, method: str, **params) -> dict | list:
        if not self.key:
            raise AccessDenied("ВК: в .env не заполнен VK_SERVICE_KEY")
        # ключ уходит в теле запроса, чтобы не попасть в журналы вместе с адресом
        data = {**params, "access_token": self.key, "v": self.version, "lang": "ru"}
        for attempt in range(3):
            resp = await self.http.request("POST", API + method, data=data, proxy=self.proxy)
            try:
                body = resp.json()
            except ValueError as e:
                raise LayoutChanged("ВК: ответ не в формате JSON") from e
            if "response" in body:
                return body["response"]
            err = body.get("error") or {}
            code = err.get("error_code", 0)
            if code in RATE:
                if attempt < 2 and code == 6:
                    continue  # паузу держит Http.min_gap
                raise RateLimited("ВК: превышен лимит запросов", 60)
            if code in DENIED:
                raise AccessDenied(f"ВК: {DENIED[code]}")
            raise CollectError(f"ВК: ошибка {code}: {err.get('error_msg', 'без описания')}")
        raise RateLimited("ВК: превышен лимит запросов", 60)

    async def check(self, ext_id: str) -> SourceInfo:
        if not re.fullmatch(r"-?\d+", ext_id):
            found = await self._call("utils.resolveScreenName", screen_name=ext_id)
            if not found:
                raise AccessDenied(f"ВК: страница {ext_id} не найдена")
            if found["type"] not in ("group", "page", "event"):
                raise AccessDenied("ВК: это личная страница, а не сообщество. Личные страницы не собираем")
            ext_id = f"-{found['object_id']}"
        if not ext_id.startswith("-"):
            raise AccessDenied("ВК: это личная страница, а не сообщество. Личные страницы не собираем")
        info = await self._call("groups.getById", group_id=ext_id[1:])
        groups = info.get("groups", []) if isinstance(info, dict) else info
        if not groups:
            raise AccessDenied("ВК: сообщество не найдено")
        g = groups[0]
        if g.get("deactivated"):
            raise AccessDenied("ВК: сообщество удалено или заблокировано")
        if g.get("is_closed"):
            raise AccessDenied("ВК: сообщество закрытое, читать его нельзя")
        return SourceInfo(
            "vk", ext_id, f"https://vk.com/{g.get('screen_name') or 'club' + ext_id[1:]}", g["name"], "api"
        )

    async def fetch_new(self, ext_id: str, cursor: str = "", limit: int = 20) -> list[RawPost]:
        last, offset, fresh = cursor_int(cursor), 0, {}
        while True:
            page = await self._call(
                "wall.get", owner_id=ext_id, count=100 if last else min(limit + 1, 100), offset=offset
            )
            items = page.get("items") if isinstance(page, dict) else None
            if items is None:
                raise LayoutChanged("ВК: в ответе wall.get нет списка записей")
            for item in items:
                post = parse_item(item, ext_id)
                if int(post.ext_id) > last:
                    fresh[post.ext_id] = post
            offset += len(items)
            # закреп стоит первым и может быть старым, поэтому смотрим на последнюю запись страницы
            reached = not items or int(items[-1]["id"]) <= last
            if not last or reached or offset >= 500:
                break
        posts = sorted(fresh.values(), key=lambda p: int(p.ext_id))
        return posts if last else posts[-limit:]

    async def fetch_one(self, ext_id: str, post_id: str) -> RawPost | None:
        page = await self._call("wall.getById", posts=f"{ext_id}_{post_id}")
        items = page.get("items", []) if isinstance(page, dict) else page
        items = [i for i in items if not i.get("is_deleted")]
        return parse_item(items[0], ext_id) if items else None
