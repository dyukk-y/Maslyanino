"""Единая модель поста и общий интерфейс адаптеров площадок."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

PLATFORM_NAMES = {"vk": "ВК", "tg": "Telegram", "max": "MAX"}


class CollectError(Exception):
    """Источник не отдал посты. `message` показываем админу как есть."""

    retryable = True


class AccessDenied(CollectError):
    """Закрыто, удалено или нет ключа: повторять сразу бессмысленно."""

    retryable = False


class LayoutChanged(CollectError):
    """Страница открылась, но ожидаемых полей нет: сломалась вёрстка, а не кончились новости."""

    retryable = False


class RateLimited(CollectError):
    def __init__(self, message: str, retry_after: float = 1.0):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(slots=True)
class Media:
    kind: str  # photo / video / doc / audio / poll / link
    url: str = ""
    title: str = ""


@dataclass(slots=True)
class RawPost:
    platform: str
    source_ext_id: str
    ext_id: str
    url: str
    published_at: datetime
    text: str = ""
    links: list[str] = field(default_factory=list)
    media: list[Media] = field(default_factory=list)
    is_ad: bool = False
    is_repost: bool = False
    is_pinned: bool = False
    repost_of: str = ""  # ссылка на первоисточник
    edited_at: datetime | None = None


@dataclass(slots=True)
class SourceInfo:
    platform: str
    ext_id: str
    url: str
    title: str
    method: str = "web"


class Collector(Protocol):
    platform: str

    async def check(self, ext_id: str) -> SourceInfo:
        """Проверяет доступ. Бросает CollectError с понятной причиной."""

    async def fetch_new(self, ext_id: str, cursor: str = "", limit: int = 20) -> list[RawPost]:
        """Посты новее курсора, от старых к новым."""

    async def fetch_one(self, ext_id: str, post_id: str) -> RawPost | None:
        """Один пост; None — удалён."""


def cursor_int(value: str) -> int:
    return int(value) if value.isdigit() else 0
