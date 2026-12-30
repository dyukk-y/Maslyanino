"""Определение площадки по ссылке."""

import re

TG_RESERVED = {
    "joinchat",
    "addlist",
    "share",
    "proxy",
    "socks",
    "iv",
    "addstickers",
    "c",
    "login",
    "setlanguage",
}
VK_RESERVED = {
    "feed",
    "im",
    "friends",
    "groups",
    "video",
    "audio",
    "photo",
    "market",
    "away.php",
    "share.php",
    "app",
    "login",
    "docs",
    "clips",
}
MAX_RESERVED = {"join", "download", "help", "privacy", "terms", "login", "u", "settings"}

_URL = re.compile(
    r"(?:https?://)?(?:www\.|m\.|web\.)?(?P<host>vk\.com|vk\.ru|vkontakte\.ru|t\.me|telegram\.me|max\.ru)/(?P<path>[^\s<>\"'()\[\]]+)",
    re.I,
)


def parse_link(link: str) -> tuple[str, str] | None:
    """`https://t.me/s/name/12` → ("tg", "name"). None — не похоже на открытое сообщество."""
    link = link.strip()
    if m := re.fullmatch(r"@([A-Za-z]\w{3,31})", link):
        return "tg", m[1].lower()
    m = _URL.match(link)
    if not m:
        return None
    parts = [p for p in re.split(r"[/?#]", m["path"].rstrip(".,;:!")) if p]
    if not parts:
        return None
    host = m["host"].lower()
    if host in ("t.me", "telegram.me"):
        if parts[0] == "s" and len(parts) > 1:
            parts = parts[1:]
        name = parts[0].lower()
        ok = re.fullmatch(r"[a-z]\w{3,31}", name) and name not in TG_RESERVED
        return ("tg", name) if ok else None
    if host == "max.ru":
        name = parts[0]
        ok = re.fullmatch(r"[A-Za-z0-9_\-.]{3,64}", name) and name.lower() not in MAX_RESERVED
        return ("max", name) if ok else None
    name = parts[0].lower()
    if w := re.match(r"wall(-?\d+)_\d+", name):
        return "vk", w[1]
    if g := re.fullmatch(r"(?:club|public|event)(\d+)", name):
        return "vk", f"-{g[1]}"
    ok = re.fullmatch(r"[a-z0-9_.]{3,64}", name) and name not in VK_RESERVED
    return ("vk", name) if ok else None


def find_links(text: str) -> list[tuple[str, str]]:
    """Все сообщества, на которые ссылается текст, без повторов."""
    found = [parse_link(m.group(0)) for m in _URL.finditer(text)]
    return list(dict.fromkeys(x for x in found if x))
