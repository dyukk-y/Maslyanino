"""HTTP-клиент сборщиков: таймауты, паузы между запросами, повтор с растущей задержкой."""

import asyncio
import random
import time

import httpx

from vestnik.collectors.base import AccessDenied, CollectError, RateLimited

# называемся программой: MAX в этом случае отдаёт посты прямо в странице и честный код 404
USER_AGENT = "VestnikBot/0.1 (local news reader)"
MAX_BYTES = 8 * 1024 * 1024


class Http:
    def __init__(
        self, min_gap: float = 1.0, retries: int = 3, transport: httpx.AsyncBaseTransport | None = None
    ):
        self.min_gap = min_gap
        self.retries = retries
        self._transport = transport
        self._clients: dict[str, httpx.AsyncClient] = {}
        self._last: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _client(self, proxy: str) -> httpx.AsyncClient:
        if proxy not in self._clients:
            self._clients[proxy] = httpx.AsyncClient(
                proxy=proxy or None,
                transport=self._transport,
                timeout=httpx.Timeout(20, connect=10),
                headers={"User-Agent": USER_AGENT, "Accept-Language": "ru"},
            )
        return self._clients[proxy]

    async def _wait_turn(self, host: str) -> None:
        async with self._locks.setdefault(host, asyncio.Lock()):
            pause = self._last.get(host, 0) + self.min_gap - time.monotonic()
            if pause > 0:
                await asyncio.sleep(pause)
            self._last[host] = time.monotonic()

    async def request(
        self, method: str, url: str, *, proxy: str = "", follow: bool = False, tries: int = 0, **kw
    ) -> httpx.Response:
        """Возвращает ответ 2xx/3xx/404. Остальное — CollectError после повторов."""
        host = httpx.URL(url).host
        error: CollectError = CollectError(f"{host}: нет ответа")
        tries = tries or self.retries
        for attempt in range(tries):
            await self._wait_turn(host)
            try:
                resp = await self._client(proxy).request(method, url, follow_redirects=follow, **kw)
            except httpx.HTTPError as e:
                error = CollectError(f"{host}: нет связи ({type(e).__name__})")
            else:
                if resp.status_code < 400 or resp.status_code == 404:
                    if len(resp.content) > MAX_BYTES:
                        raise CollectError(f"{host}: слишком большой ответ")
                    return resp
                if resp.status_code == 429:
                    after = resp.headers.get("retry-after", "")
                    error = RateLimited(
                        f"{host}: слишком частые запросы", float(after) if after.isdigit() else 5.0
                    )
                elif resp.status_code < 500:
                    raise AccessDenied(f"{host}: доступ запрещён (код {resp.status_code})")
                else:
                    error = CollectError(f"{host}: сервер отвечает ошибкой {resp.status_code}")
            if attempt + 1 < tries:
                delay = getattr(error, "retry_after", 0) or 2**attempt
                await asyncio.sleep(min(delay, 60) * (1 + random.random() * 0.3) * self.min_gap)
        raise error

    async def close(self) -> None:
        for c in self._clients.values():
            await c.aclose()
