"""Конвейер: из сырого поста получает решение. Не знает ни о базе, ни о Telegram."""

from collections.abc import Callable
from dataclasses import dataclass, field

from vestnik.collectors.base import RawPost
from vestnik.collectors.links import find_links
from vestnik.pipeline import ads, forbidden, junk, locality, topics
from vestnik.pipeline.clean import clean
from vestnik.pipeline.dedup import Known, find_duplicate
from vestnik.pipeline.text import normalize, text_hash


@dataclass(slots=True)
class SourceRules:
    ext_id: str = ""
    platform: str = ""
    is_local: bool = True
    trust: int = 1
    stop_words: list[str] = field(default_factory=list)
    topic_key: str = ""  # закреплённая тема источника
    urgent_to_mixed: bool = True


@dataclass(slots=True)
class Context:
    source: SourceRules = field(default_factory=SourceRules)
    known: list[Known] = field(default_factory=list)
    repeats: Callable[[str], int] = lambda _hash: 0
    labelled: Callable[[str], bool | None] = lambda _hash: None  # решение модератора по точному тексту
    learned: dict[str, int] = field(default_factory=dict)
    keywords: dict[str, list[str]] = field(default_factory=dict)  # слова тем из панели
    hint: topics.Choice | None = None  # мнение языковой модели; слушаем, только если правила не уверены
    gossipy: bool = False  # в источнике много обсуждений людей: сам из него не выходит ни один пост
    image_hash: str = ""
    ad_reject: int = 60
    ad_review: int = 30
    topic_min: int = 60
    dup_threshold: int = 88


@dataclass(slots=True)
class Decision:
    status: str  # ok / review / rejected / forbidden / duplicate
    stage: str = ""
    reasons: list[str] = field(default_factory=list)
    text: str = ""
    topic: str = ""
    confidence: int = 0
    topic_unsure: bool = False
    urgent: bool = False
    ad_score: int = 0
    text_hash: str = ""
    norm_text: str = ""
    duplicate_of: int | None = None


def process(raw: RawPost, ctx: Context) -> Decision:
    src = ctx.source
    d = Decision("ok", text_hash=text_hash(raw.text))

    ban = forbidden.check(raw.text)
    if ban.never:
        # текст наружу не отдаём: хранить такое нельзя
        return Decision("forbidden", "запрещено", [ban.never], text_hash=d.text_hash)

    d.text = clean(raw.text, (raw.platform, src.ext_id or raw.source_ext_id))
    d.norm_text = normalize(d.text)
    d.text_hash = text_hash(d.text) or d.text_hash
    kinds = [m.kind for m in raw.media]

    if sw := junk.has_stop_word(raw.text, src.stop_words):
        return _stop(d, "rejected", "стоп-слово", [f"стоп-слово источника «{sw}»"])

    label = ctx.labelled(d.text_hash) if d.text_hash else None
    own = (raw.platform, src.ext_id or raw.source_ext_id)
    channels = [
        x for x in find_links("\n".join([raw.text, *raw.links])) if x[0] in ("tg", "max") and x != own
    ]
    repeats = ctx.repeats(d.text_hash)
    verdict = ads.judge(
        raw.text,
        raw.links,
        marked=raw.is_ad,
        media_kinds=kinds,
        trust=src.trust,
        repeats=repeats,
        other_channels=len(channels),
        learned=ctx.learned,
    )
    d.ad_score = 100 if label is True else 0 if label is False else verdict.score
    if label is True:
        return _stop(d, "rejected", "реклама", ["модератор уже отметил этот текст как рекламу"])
    if d.ad_score >= ctx.ad_reject:
        return _stop(d, "rejected", "реклама", verdict.reasons)

    if reason := junk.check(d.text, kinds):
        return _stop(d, "rejected", "мусор", [reason])

    local = locality.mentions_local(raw.text)
    foreign = junk.is_foreign_repost(raw.is_repost, local)
    region = src.is_local and locality.mentions_region(raw.text)
    if foreign and not region:
        return _stop(d, "rejected", "местность", ["репост без связи с округом"])
    ok, why = locality.check(raw.text, src.is_local)
    if not ok:
        return _stop(d, "rejected", "местность", [why])

    dup = find_duplicate(d.text_hash, d.norm_text, ctx.image_hash, ctx.known, ctx.dup_threshold)
    if dup is not None:
        d.duplicate_of = dup
        return _stop(d, "duplicate", "дубль", ["такой пост уже есть"])
    if repeats and label is None:
        return _stop(
            d, "rejected", "мусор", ["повторно поднятая запись: этот текст уже был в последние 30 дней"]
        )

    d.text, hidden = forbidden.hide_contacts(d.text)

    choice = topics.choose(d.text, ctx.keywords)
    d.urgent = choice.key == "urgent" and choice.confidence >= ctx.topic_min
    if src.topic_key and not (d.urgent and src.urgent_to_mixed):
        d.topic, d.confidence = src.topic_key, 100
    else:
        if choice.confidence < ctx.topic_min and ctx.hint and ctx.hint.confidence >= ctx.topic_min:
            choice = ctx.hint
        d.topic, d.confidence = choice.key, choice.confidence
        d.topic_unsure = d.confidence < ctx.topic_min

    review = [why] if why else []
    if foreign:
        review.append("репост о всей области")
    if ctx.gossipy:
        review.append("в источнике обсуждают людей, проверьте пост")
    if ban.manual:
        review.append(f"только вручную: {ban.manual}")
    if d.ad_score >= ctx.ad_review:
        review.append("похоже на рекламу: " + "; ".join(verdict.reasons))
    if hidden:
        review.append("убраны чужие контакты")
    if d.topic_unsure:
        review.append(f"тема под вопросом ({choice.why})")
    if review:
        return _stop(d, "review", "проверка", review)
    d.stage = "готово"
    return d


def _stop(d: Decision, status: str, stage: str, reasons: list[str]) -> Decision:
    d.status, d.stage, d.reasons = status, stage, reasons
    return d
