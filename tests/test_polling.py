from datetime import timedelta

import pytest

from vestnik.collectors.base import CollectError, RawPost
from vestnik.db.models import Post, Source, now
from vestnik.services import polling
from vestnik.services.logs import scrub


class FakeCollector:
    platform = "tg"

    def __init__(self):
        self.posts, self.error = [], None

    async def fetch_new(self, ext_id, cursor="", limit=20):
        if self.error:
            raise self.error
        return [p for p in self.posts if int(p.ext_id) > int(cursor or 0)][-limit:]


class FakeRegistry:
    def __init__(self, c):
        self.c = c

    def get(self, *a):
        return self.c


def raw(i):
    return RawPost(
        "tg", "chan", str(i), f"https://t.me/chan/{i}", now() - timedelta(hours=10 - i), f"текст {i}"
    )


@pytest.fixture
def source(db):
    with db.session() as s:
        src = Source(platform="tg", ext_id="chan", url="https://t.me/chan")
        s.add(src)
        s.flush()
        return src.id


def store(db, sid, posts):
    with db.session() as s:
        s.add_all(
            Post(source_id=sid, platform="tg", ext_id=p.ext_id, published_at=p.published_at) for p in posts
        )
        polling.commit_cursor(s, sid, posts)


async def test_second_run_brings_no_duplicates(db, source):
    c = FakeCollector()
    c.posts = [raw(1), raw(2)]
    r = await polling.poll(db, FakeRegistry(c), source)
    assert r.first_time and len(r.new_posts) == 2
    # упали до записи: курсор не сдвинут, посты придут снова
    assert len((await polling.poll(db, FakeRegistry(c), source)).new_posts) == 2
    store(db, source, r.new_posts)
    assert (await polling.poll(db, FakeRegistry(c), source)).new_posts == []
    c.posts.append(raw(3))
    assert [p.ext_id for p in (await polling.poll(db, FakeRegistry(c), source)).new_posts] == ["3"]


async def test_empty_feed_after_posts_is_an_error(db, source):
    c = FakeCollector()
    c.posts = [raw(1)]
    store(db, source, (await polling.poll(db, FakeRegistry(c), source)).new_posts)
    c.posts = []
    assert "пустая" in (await polling.poll(db, FakeRegistry(c), source)).error


async def test_paused_after_five_errors(db, source):
    c = FakeCollector()
    c.error = CollectError("сайт лежит")
    results = [await polling.poll(db, FakeRegistry(c), source) for _ in range(5)]
    assert [r.paused for r in results] == [False] * 4 + [True]
    with db.session() as s:
        assert not s.get(Source, source).enabled
        assert polling.due_sources(s) == []


def test_interval_follows_frequency():
    busy = [now() - timedelta(minutes=5 * i) for i in range(10)]
    quiet = [now() - timedelta(days=i) for i in range(10)]
    assert polling.tune_interval("max", busy, 900) < 1200
    assert polling.tune_interval("max", quiet, 900) == polling.MAX_INTERVAL


def test_logs_hide_secrets_and_phones():
    token = "123456789:" + "A" * 35
    out = scrub(f"{token} access_token=abc&x=1 звоните 8 (900) 000-00-00 ключ zzz", ["zzz"])
    assert token not in out and "abc" not in out and "900" not in out and "zzz" not in out
