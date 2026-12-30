"""Обучение антирекламы на кнопках модератора."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from vestnik.db.models import LabelledText, LearnedPhrase
from vestnik.pipeline.ads import phrases

MIN_VOTES = 2


def teach(s: Session, text: str, text_hash: str, is_ad: bool, by: int) -> None:
    old = s.get(LabelledText, text_hash) if text_hash else None
    if old and old.is_ad == is_ad:
        return
    if text_hash:
        s.merge(LabelledText(text_hash=text_hash, is_ad=is_ad, by=by))
    for p in phrases(text):
        row = s.get(LearnedPhrase, p[:96])
        if row is None:
            row = LearnedPhrase(phrase=p[:96], ad=0, ok=0)
            s.add(row)
        if is_ad:
            row.ad += 1
            row.ok = max(row.ok - 1, 0) if old else row.ok
        else:
            row.ok += 1
            row.ad = max(row.ad - 1, 0) if old else row.ad


def weights(s: Session) -> dict[str, int]:
    """Фраза влияет, только если за неё не меньше двух голосов и мнения не поровну."""
    out = {}
    for r in s.scalars(select(LearnedPhrase).where(LearnedPhrase.ad + LearnedPhrase.ok >= MIN_VOTES)):
        diff = r.ad - r.ok
        if abs(diff) >= MIN_VOTES:
            out[r.phrase] = max(-10, min(10, diff * 2))
    return out


def label(s: Session, text_hash: str) -> bool | None:
    row = s.get(LabelledText, text_hash)
    return row.is_ad if row else None
