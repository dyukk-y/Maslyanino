"""Резервная копия базы средствами SQLite: безопасна при работающем боте."""

import sqlite3
from datetime import datetime
from pathlib import Path

from vestnik.config import TZ, Env

KEEP = 7


def make(env: Env) -> Path:
    env.backup_dir.mkdir(parents=True, exist_ok=True)
    path = env.backup_dir / f"vestnik-{datetime.now(TZ):%Y%m%d-%H%M%S}.db"
    src, dst = sqlite3.connect(env.db_path), sqlite3.connect(path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    for old in sorted(env.backup_dir.glob("vestnik-*.db"))[:-KEEP]:
        old.unlink()
    return path


def made_today(env: Env) -> bool:
    return any(env.backup_dir.glob(f"vestnik-{datetime.now(TZ):%Y%m%d}-*.db"))
