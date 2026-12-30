import httpx
import pytest

from vestnik.collectors.http import Http
from vestnik.db import Database


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db").migrate()
    yield d
    d.close()


@pytest.fixture
def fake_http():
    """fake_http(обработчик) → клиент, который никогда не ходит в сеть."""
    return lambda handler: Http(min_gap=0, transport=httpx.MockTransport(handler))


@pytest.fixture
def world(tmp_path):
    from fake_tg import World

    w = World(tmp_path)
    yield w
    w.db.close()
