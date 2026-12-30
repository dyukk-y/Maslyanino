from datetime import timedelta
from itertools import count

from vestnik.collectors.base import Media, RawPost
from vestnik.db.models import Source, now
from vestnik.services import settings
from vestnik.services.topics import by_key, ensure_defaults

_ids = count(1)


def raw(text, *, platform="vk", source="-5", hours_ago=1, photo="", **kw):
    i = next(_ids)
    media = [Media("photo", photo)] if photo else []
    return RawPost(
        platform,
        source,
        str(i),
        f"https://example.test/{platform}/{i}",
        now() - timedelta(hours=hours_ago),
        text,
        media=media,
        **kw,
    )


def setup(db, mode="auto", **source_kw):
    """База с темами и одним источником. Возвращает ID источника."""
    with db.session() as s:
        ensure_defaults(s)
        settings.put(s, "mode", mode)
        for t in (
            "urgent",
            "utilities",
            "news",
            "events",
            "market",
            "housing",
            "jobs",
            "rides",
            "lostfound",
            "qa",
        ):
            by_key(s, t).thread_id = 100 + by_key(s, t).id
        return add_source(s, **source_kw)


def add_source(s, platform="vk", ext_id="-5", title="Группа", **kw):
    src = Source(
        platform=platform,
        ext_id=ext_id,
        url="https://vk.com/club5",
        title=title,
        onboarded=kw.pop("onboarded", True),
        **kw,
    )
    s.add(src)
    s.flush()
    return src.id
