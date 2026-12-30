"""Модерация чата без Telegram: баллы спама, флуд, массовый заход, лестница наказаний."""

import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vestnik.db.models import ChatMember, Penalty, now
from vestnik.pipeline import ads
from vestnik.pipeline.forbidden import INTIM
from vestnik.pipeline.text import low
from vestnik.pipeline.topics import choose
from vestnik.services import settings

LINK = re.compile(r"https?://|\bt\.me/|\bwa\.me/|@\w{4,}")


@dataclass(slots=True)
class SpamVerdict:
    score: int = 0
    reasons: list[str] = field(default_factory=list)


def spam_score(text: str, links: int, is_forward: bool, is_newcomer: bool, mentions: int = 0) -> SpamVerdict:
    ad = ads.judge(text)
    v = SpamVerdict(ad.score, list(ad.reasons))

    def add(points: int, why: str) -> None:
        v.score += points
        v.reasons.append(f"{why} +{points}")

    t = low(text)
    if INTIM.search(t):
        add(60, "интим")
    if re.search(r"(?:заработ|доход|подработ)\w*(?:.|\n){0,120}(?:лс|личк|пиш)|пиши(?:те)? [\"«]?\+", t):
        add(50, "зазывает на заработок")
    if links and ad.score >= 20:
        add(15, "реклама со ссылкой")
    if is_newcomer and (links or is_forward):
        add(25, "новичок сразу шлёт ссылки")
    if mentions >= 5:
        add(30, "много упоминаний")
    if re.search(r"[a-z][а-я]|[а-я][a-z]", t) and is_newcomer:
        add(20, "подмена букв в словах")
    v.score = min(v.score, 100)
    return v


class Flood:
    """Счётчик сообщений в памяти: после перезапуска начинается заново, это не страшно."""

    def __init__(self):
        self._hits: dict[int, deque[float]] = defaultdict(deque)

    def hit(self, user_id: int, limit: int, seconds: int, at: float | None = None) -> bool:
        """True — человек превысил лимит."""
        at = time.monotonic() if at is None else at
        q = self._hits[user_id]
        q.append(at)
        while q and at - q[0] > seconds:
            q.popleft()
        if len(q) > limit:
            q.clear()  # одно наказание за один залп
            return True
        if len(self._hits) > 5000:
            self._hits = defaultdict(
                deque, {k: v for k, v in self._hits.items() if v and at - v[-1] < seconds}
            )
        return False


def is_newcomer(s: Session, user_id: int) -> bool:
    row = s.get(ChatMember, user_id)
    return row is not None and row.joined_at > now() - timedelta(hours=settings.get(s, "newcomer_hours"))


def active_warnings(s: Session, user_id: int) -> int:
    """Предупреждения сгорают через 30 дней (настройка warn_days)."""
    since = now() - timedelta(days=settings.get(s, "warn_days"))
    q = select(func.count(Penalty.id)).where(
        Penalty.user_id == user_id, Penalty.kind == "warn", Penalty.revoked.is_(False), Penalty.at >= since
    )
    return s.scalar(q) or 0


def next_step(s: Session, user_id: int, reason: str) -> Penalty:
    """Записывает нарушение и выбирает ступень: предупреждение → мут → бан."""
    s.add(warn := Penalty(user_id=user_id, kind="warn", reason=reason))
    s.flush()
    count = active_warnings(s, user_id)
    if count >= settings.get(s, "warns_to_ban"):
        extra = Penalty(user_id=user_id, kind="ban", reason=reason)
    elif count >= settings.get(s, "warns_to_mute"):
        extra = Penalty(
            user_id=user_id,
            kind="mute",
            reason=reason,
            until=now() + timedelta(hours=settings.get(s, "mute_hours")),
        )
    else:
        return warn
    s.add(extra)
    s.flush()
    return extra


def better_topic(text: str, current_key: str) -> str:
    """Ключ более подходящей темы или пустая строка. Только при высокой уверенности."""
    if len(text.split()) < 4:
        return ""
    c = choose(text)
    strict = {"market", "housing", "jobs", "rides", "lostfound"}  # в них пишут объявления, путаница мешает
    return (
        c.key
        if c.confidence >= 85 and c.key != current_key and c.key in strict and current_key not in ("urgent",)
        else ""
    )
