"""База: SQLite в режиме WAL, синхронные короткие сессии."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

MIGRATIONS = Path(__file__).parent / "migrations"


def make_engine(path: Path | str) -> Engine:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path}")

    @event.listens_for(engine, "connect")
    def _pragmas(conn, _record):
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()

    return engine


def migrate(engine: Engine) -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")


class Database:
    def __init__(self, path: Path | str):
        self.path = path
        self.engine = make_engine(path)
        self._maker = sessionmaker(self.engine, expire_on_commit=False)

    def migrate(self) -> "Database":
        migrate(self.engine)
        return self

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Одна транзакция: успешный выход — commit, исключение — rollback."""
        with self._maker() as s, s.begin():
            yield s

    def close(self) -> None:
        self.engine.dispose()
