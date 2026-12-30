"""Необязательные модули. Каждый включается только своим ключом в .env и без него не мешает работе."""

import logging

log = logging.getLogger(__name__)


async def attach(app) -> None:
    return None
