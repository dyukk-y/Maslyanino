"""Общий набор зависимостей, который получает каждый обработчик."""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from html import escape

import httpx
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup

from vestnik.collectors.base import CollectError
from vestnik.collectors.registry import Registry
from vestnik.config import Env
from vestnik.db import Database
from vestnik.pipeline.topics import Choice
from vestnik.services import roles
from vestnik.services.logs import scrub

log = logging.getLogger(__name__)


@dataclass
class App:
    bot: Bot
    db: Database
    registry: Registry
    env: Env
    username: str = ""
    wake: asyncio.Event = field(default_factory=asyncio.Event)  # будит публикацию сразу после решения

    ask_topic: Callable[[str, dict[str, str]], Awaitable[Choice | None]] | None = None  # языковая модель

    # (сервер, прокси) → (неудач подряд, до какого времени не трогать)
    dead_images: dict[tuple[str, str], tuple[int, float]] = field(default_factory=dict)
    _tasks: set = field(default_factory=set)

    def spawn(self, coro) -> None:
        """Фоновая задача: держим ссылку, чтобы её не удалил сборщик мусора."""
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @property
    def owner(self) -> int:
        return self.env.owner_id

    def can(self, user_id: int, permission: str) -> bool:
        with self.db.session() as s:
            return roles.can(s, user_id, self.owner, permission)

    async def fetch_image(self, url: str, proxy: str = "") -> bytes | None:
        """Картинка необязательна: одна попытка, а молчащий сервер картинок на время пропускаем."""
        if url.startswith("tg:"):
            try:
                return (await self.bot.download(url[3:])).read()
            except TelegramAPIError as e:
                log.info("картинка не загружена: %s", e)
                return None
        if url.startswith("telethon:"):
            reader = self.registry.extra.get(("tg", "telethon"))
            try:
                return await reader.download(url) if reader else None
            except CollectError as e:
                log.info("картинка не загружена: %s", e)
                return None
        host = (httpx.URL(url).host, proxy)
        fails, until = self.dead_images.get(host, (0, 0.0))
        if time.monotonic() < until:
            return None
        try:
            resp = await self.registry.http.request("GET", url, proxy=proxy, follow=True, tries=1, timeout=10)
        except CollectError as e:
            log.info("картинка не загружена: %s", e)
            self.dead_images[host] = (fails + 1, time.monotonic() + 600 if fails >= 2 else 0.0)
            return None
        self.dead_images.pop(host, None)
        ok = resp.status_code == 200 and resp.headers.get("content-type", "").startswith("image/")
        return resp.content if ok else None

    async def tell(self, user_id: int, text: str, markup: InlineKeyboardMarkup | None = None) -> bool:
        try:
            await self.bot.send_message(user_id, text, reply_markup=markup, parse_mode="HTML")
            return True
        except TelegramAPIError as e:
            log.info("сообщение не доставлено: %s", e)
            return False

    async def alert(self, text: str, permission: str = "sources") -> None:
        """Сообщение о поломке обычным текстом."""
        await self.tell_staff(permission, f"⚠️ {escape(text, quote=False)}")

    async def tell_staff(
        self, permission: str, text: str, markup: InlineKeyboardMarkup | None = None
    ) -> None:
        with self.db.session() as s:
            ids = roles.staff(s, self.owner, permission)
        for uid in ids:
            await self.tell(uid, scrub(text, self.env.secrets()), markup)
