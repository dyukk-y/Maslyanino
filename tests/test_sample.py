"""Пороги из раздела 12 на обезличенной выборке настоящих постов (Telegram и MAX, декабрь 2026).

Метки: F — обсуждение людей, A — реклама, J — мусор, N — не про округ, остальное — допустимые темы.
Обсуждения людей переписаны вручную с выдуманными именами, посты соседних городов — с заменой города.
"""

import json
from collections import Counter
from pathlib import Path

import pytest
from helpers import raw

from vestnik.collectors.base import Media
from vestnik.pipeline.engine import Context, SourceRules, process

ROWS = json.loads((Path(__file__).parent / "data/sample.json").read_text(encoding="utf-8"))


def decide(row):
    source = SourceRules(platform="tg", ext_id="x", is_local=row["label"] != "N")
    post = raw(row["text"], platform="tg", source="x", is_repost=row.get("repost", False))
    post.media = [Media(k) for k in row.get("media", [])]
    return process(post, Context(source=source))


@pytest.fixture(scope="module")
def results():
    return [(r["label"], decide(r)) for r in ROWS]


def test_sample_is_big_enough():
    assert len(ROWS) >= 150


def test_people_are_never_discussed(results):
    assert [d for label, d in results if label == "F" and d.status not in ("forbidden", "review")] == []


def test_ads_do_not_get_through(results):
    ads = [d.status for label, d in results if label == "A"]
    assert ads and ads.count("ok") <= 0.05 * len(ads)


def test_good_posts_survive(results):
    good = Counter(d.status for label, d in results if label not in "FAJN")
    assert good["rejected"] + good["forbidden"] <= 0.03 * good.total()


def test_topics_are_right(results):
    auto = [d.topic in label.split(",") for label, d in results if label not in "FAJN" and d.status == "ok"]
    assert len(auto) >= 50 and sum(auto) >= 0.9 * len(auto)


def test_other_places_do_not_get_through(results):
    assert [d for label, d in results if label == "N" and d.status == "ok"] == []
