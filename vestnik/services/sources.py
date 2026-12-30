"""Источники: добавить ссылкой, показать, что вышло бы, выгрузить и загрузить список."""

import csv
import io
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from vestnik.collectors.base import CollectError, RawPost, SourceInfo
from vestnik.collectors.links import parse_link
from vestnik.collectors.registry import Registry
from vestnik.db import Database
from vestnik.db.models import Candidate, Source, Topic
from vestnik.pipeline.engine import Context, Decision, SourceRules, process
from vestnik.pipeline.locality import mentions_local
from vestnik.services import intake
from vestnik.services.topics import by_key


@dataclass(slots=True)
class Added:
    link: str
    source_id: int = 0
    title: str = ""
    error: str = ""
    existed: bool = False


def split_links(text: str) -> list[str]:
    return list(
        dict.fromkeys(
            x.strip(" ,;<>") for x in text.replace(",", " ").split() if parse_link(x.strip(" ,;<>"))
        )
    )


def looks_local(title: str, posts: list[RawPost]) -> bool:
    """Местный источник: округ назван в имени или хотя бы в трети постов."""
    if mentions_local(title):
        return True
    return bool(posts) and sum(mentions_local(p.text) for p in posts) * 3 >= len(posts)


async def add(db: Database, registry: Registry, link: str) -> Added:
    """Новый источник создаётся на паузе: включает его владелец после просмотра постов."""
    parsed = parse_link(link)
    if not parsed:
        return Added(link, error="не похоже на ссылку ВК, Telegram или MAX")
    platform, ext_id = parsed
    try:
        info: SourceInfo = await registry.get(platform).check(ext_id)
        posts = await registry.get(platform, info.method).fetch_new(info.ext_id, "", 10)
    except CollectError as e:
        return Added(link, error=str(e))
    with db.session() as s:
        old = s.scalar(select(Source).where(Source.platform == platform, Source.ext_id == info.ext_id))
        if old:
            return Added(link, old.id, old.title, existed=True)
        src = Source(
            platform=platform,
            ext_id=info.ext_id,
            url=info.url,
            title=info.title,
            method=info.method,
            enabled=False,
            is_local=looks_local(info.title, posts),
        )
        s.add(src)
        for c in s.scalars(
            select(Candidate).where(
                Candidate.platform == platform, Candidate.ext_id.in_([ext_id, info.ext_id])
            )
        ):
            c.status = "added"
        s.flush()
        return Added(link, src.id, src.title)


async def sample(
    db: Database, registry: Registry, source_id: int, limit: int = 5, depth: int = 20
) -> list[tuple[RawPost, Decision]]:
    """Последние посты после фильтров. В базу ничего не пишет."""
    with db.session() as s:
        src = s.get(Source, source_id)
        platform, method, ext_id, proxy = src.platform, src.method, src.ext_id, src.proxy
    posts = await registry.get(platform, method, proxy).fetch_new(ext_id, "", depth)
    with db.session() as s:
        ctx = intake.build_context(s, s.get(Source, source_id))
        ctx.known = []
        results = [(p, process(p, ctx)) for p in reversed(posts)]
    return results[:limit]


async def preview_link(
    registry: Registry, link: str, limit: int = 30
) -> tuple[SourceInfo, list[tuple[RawPost, Decision]]]:
    """Прогон источника через конвейер без базы: для команды preview."""
    parsed = parse_link(link)
    if not parsed:
        raise CollectError("не похоже на ссылку ВК, Telegram или MAX")
    platform, ext_id = parsed
    info = await registry.get(platform).check(ext_id)
    posts = await registry.get(platform, info.method).fetch_new(info.ext_id, "", limit)
    ctx = Context(
        source=SourceRules(ext_id=info.ext_id, platform=platform, is_local=looks_local(info.title, posts))
    )
    from vestnik.pipeline.dedup import Known

    results = []
    for i, p in enumerate(posts):
        d = process(p, ctx)
        if d.status in ("ok", "review"):
            ctx.known.append(Known(i, d.text_hash, d.norm_text))
        results.append((p, d))
    return info, results


FIELDS = [
    "url",
    "title",
    "enabled",
    "mode",
    "trust",
    "is_local",
    "interval_s",
    "auto_interval",
    "take_photos",
    "full_text",
    "topic",
    "stop_words",
]


def export_csv(s: Session) -> str:
    out = io.StringIO()
    w = csv.DictWriter(out, FIELDS)
    w.writeheader()
    for src in s.scalars(select(Source).order_by(Source.id)):
        row = {f: getattr(src, f) for f in FIELDS if f not in ("topic", "stop_words")}
        w.writerow(
            {**row, "topic": src.topic.key if src.topic else "", "stop_words": "|".join(src.stop_words or [])}
        )
    return out.getvalue()


def apply_row(s: Session, source_id: int, row: dict[str, str]) -> None:
    """Настройки источника из файла. Неверные значения пропускаются."""
    src = s.get(Source, source_id)
    yes = {"1", "true", "да", "True"}
    for f in ("enabled", "is_local", "auto_interval", "take_photos", "full_text"):
        if row.get(f):
            setattr(src, f, row[f] in yes)
    if row.get("mode") in ("", "review", "auto"):
        src.mode = row["mode"]
    if (row.get("trust") or "") in ("0", "1", "2"):
        src.trust = int(row["trust"])
    if (row.get("interval_s") or "").isdigit():
        src.interval_s = min(max(int(row["interval_s"]), 300), 86400)
    if row.get("topic"):
        src.topic = by_key(s, row["topic"])
    if row.get("stop_words"):
        src.stop_words = [w for w in row["stop_words"].split("|") if w]


def read_csv(text: str) -> list[dict[str, str]]:
    """Файл выгрузки или просто список ссылок."""
    if text.lstrip("\ufeff").startswith("url"):
        return [r for r in csv.DictReader(io.StringIO(text.lstrip("\ufeff"))) if r.get("url")]
    return [{"url": link} for link in split_links(text)]


def topic_title(s: Session, key: str) -> str:
    t: Topic | None = by_key(s, key)
    return t.title if t else "—"
