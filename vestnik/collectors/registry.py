"""Выбор адаптера по площадке."""

from vestnik.collectors.base import AccessDenied, CollectError, Collector, RawPost, SourceInfo
from vestnik.collectors.http import Http
from vestnik.collectors.max import MaxCollector, stamp
from vestnik.collectors.telegram import TelegramCollector
from vestnik.collectors.vk import VkCollector


class Registry:
    def __init__(self, vk_key: str = "", vk_version: str = "5.199", http: Http | None = None):
        self.http = http or Http()
        self.vk_key, self.vk_version = vk_key, vk_version
        self.extra: dict[tuple[str, str], Collector] = {}  # (площадка, способ) → необязательный адаптер

    def get(self, platform: str, method: str = "", proxy: str = "") -> Collector:
        if (platform, method) in self.extra:
            return self.extra[platform, method]
        if platform == "vk":
            return VkCollector(self.http, self.vk_key, self.vk_version, proxy)
        if platform == "tg" and method in ("", "web"):
            return TelegramCollector(self.http, proxy)
        if platform == "max" and method in ("", "web"):
            return MaxCollector(self.http, proxy)
        raise AccessDenied(f"способ чтения «{method}» для этой площадки не включён")

    async def find(self, platform: str, ext_id: str, proxy: str = "") -> SourceInfo:
        """Проверяет ссылку обычным способом, а если не вышло — подключёнными необязательными."""
        try:
            return await self.get(platform, "", proxy).check(ext_id)
        except CollectError as first:
            for (name, _), reader in self.extra.items():
                if name == platform:
                    try:
                        return await reader.check(ext_id)
                    except CollectError:
                        continue
            raise first

    async def close(self) -> None:
        await self.http.close()


def next_cursor(platform: str, posts: list[RawPost], old: str) -> str:
    """Курсор только растёт: удаление последнего поста не откатывает его назад."""
    marks = [stamp(p) if platform == "max" else int(p.ext_id) for p in posts]
    if old.isdigit():
        marks.append(int(old))
    return str(max(marks)) if marks else old
