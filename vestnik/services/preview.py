"""HTML-страница: что вышло бы из источника, в какую тему и что отсеяно."""

from html import escape

from vestnik.collectors.base import PLATFORM_NAMES, RawPost, SourceInfo
from vestnik.pipeline.engine import Decision
from vestnik.pipeline.topics import BY_KEY
from vestnik.publisher.render import Mark, compose, render

STYLE = """
body{font:16px/1.5 system-ui,sans-serif;max-width:760px;margin:0 auto;padding:24px 16px;background:#f4f5f7;color:#1c1e21}
h1{font-size:24px}h2{font-size:18px;margin-top:32px}
.card{background:#fff;border-radius:10px;padding:14px 16px;margin:12px 0;white-space:pre-line;overflow-wrap:anywhere}
.meta{font-size:13px;color:#5b6470;margin-bottom:8px;white-space:normal}.no{opacity:.75}
.tag{display:inline-block;border-radius:6px;padding:1px 8px;background:#e3e8ef}.ok .tag{background:#cdeccf}.review .tag{background:#ffe9b8}
@media(prefers-color-scheme:dark){body{background:#16181c;color:#e6e8eb}.card{background:#22252b}.meta{color:#9aa4b0}.tag{background:#363b44}.ok .tag{background:#1f5a2a}.review .tag{background:#6a4e0c}a{color:#7ab7ff}}
"""
NAMES = {
    "ok": "вышло бы",
    "review": "на проверку модератору",
    "rejected": "отсеяно",
    "forbidden": "запрещено всегда",
    "duplicate": "повтор",
}


def _card(info: SourceInfo, raw: RawPost, d: Decision, own_topic: bool) -> str:
    why = escape("; ".join(d.reasons))
    if d.status == "forbidden":
        return f'<div class="card no"><div class="meta"><span class="tag">{NAMES[d.status]}</span> {why}</div>[текст скрыт]</div>'
    title, body = compose(d.text or raw.text)
    marks = [] if own_topic else [Mark(info.platform, info.title, raw.url)]
    photos = sum(m.kind == "photo" for m in raw.media)
    passed = d.status in ("ok", "review")
    topic = f" → <b>{escape(BY_KEY[d.topic].title)}</b> ({d.confidence}%)" if passed else ""
    html = render(title, body, marks if passed else [], bool(photos)) if (title or body) else "[без текста]"
    meta = f'<span class="tag">{NAMES[d.status]}</span>{topic} · {raw.published_at:%d.%m.%Y %H:%M} · фото: {photos} · реклама: {d.ad_score} · <a href="{escape(raw.url)}">оригинал</a>'
    return f'<div class="card {d.status}{"" if passed else " no"}"><div class="meta">{meta}{f"<br>{why}" if why else ""}</div>{html}</div>'


def build_page(info: SourceInfo, results: list[tuple[RawPost, Decision]], own_topic: bool = False) -> str:
    groups = {
        "Вышло бы": ("ok",),
        "На проверку": ("review",),
        "Не вышло бы": ("rejected", "duplicate", "forbidden"),
    }
    parts = []
    for name, statuses in groups.items():
        items = [(p, d) for p, d in reversed(results) if d.status in statuses]
        cards = "".join(_card(info, p, d, own_topic) for p, d in items) or "<p>Нет.</p>"
        parts.append(f"<h2>{name}: {len(items)}</h2>{cards}")
    kind = "тема одного сообщества, без пометки" if own_topic else "сборные темы, с пометкой источника"
    return (
        f'<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{escape(info.title)}</title><style>{STYLE}</style>'
        f'<h1>{escape(info.title)}</h1><p>{PLATFORM_NAMES[info.platform]} · <a href="{escape(info.url)}">{escape(info.url)}</a> · постов: {len(results)} · {kind}</p>{"".join(parts)}</html>'
    )
