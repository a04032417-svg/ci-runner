"""Polite async HTTP client: per-host concurrency limit, small delay between
requests to the same host, retries on 429/5xx with Retry-After."""
from __future__ import annotations

import asyncio
import random
import time
from collections import defaultdict
from urllib.parse import urlparse

import httpx

UA = "Mozilla/5.0 (compatible; ShopifyStoreMonitor/1.0; +https://apify.com/dar-data)"


class Http:
    def __init__(self, per_host: int = 2, min_gap: float = 0.35, timeout: float = 20.0):
        self.c = httpx.AsyncClient(headers={"User-Agent": UA, "Accept-Language": "en"}, timeout=timeout,
                                   follow_redirects=True)
        self.per_host = per_host
        self.min_gap = min_gap
        self.sems: dict[str, asyncio.Semaphore] = defaultdict(lambda: asyncio.Semaphore(self.per_host))
        self.last: dict[str, float] = defaultdict(float)
        self.requests = 0
        self.bytes = 0
        self.statuses: dict = defaultdict(int)
        self.waited = 0.0
        self.limited: dict[str, int] = defaultdict(int)   # rate-limit answers per host
        self.deadline: dict[str, float] = {}              # per-host time budget: no more waiting after it

    async def get(self, url: str, *, accept: str = "application/json", tries: int = 3,
                  max_bytes: int = 15_000_000) -> tuple[int | str, str | None, str]:
        """Returns (status, text, final_url)."""
        host = urlparse(url).netloc
        last: int | str = "error"
        for i in range(tries):
            async with self.sems[host]:
                gap = self.min_gap - (time.monotonic() - self.last[host])
                if gap > 0:
                    await asyncio.sleep(gap + random.uniform(0, 0.15))
                self.last[host] = time.monotonic()
                self.requests += 1
                try:
                    r = await self.c.get(url, headers={"Accept": accept})
                except (httpx.TimeoutException, httpx.TransportError) as e:
                    last = type(e).__name__
                    self.statuses[last] += 1
                    await asyncio.sleep(1.5 * (i + 1))
                    continue
            self.statuses[r.status_code] += 1
            if r.status_code in (429, 430, 500, 502, 503, 504):
                last = r.status_code
                if r.status_code in (429, 430):
                    self.limited[host] += 1
                ra = r.headers.get("retry-after")
                wait = min(float(ra) if ra and ra.replace(".", "", 1).isdigit() else 2.0 * (i + 1), 10)
                if time.monotonic() + wait > self.deadline.get(host, float("inf")):
                    break   # the store's time budget is used up: return what we have instead of waiting
                self.waited += wait
                await asyncio.sleep(wait)
                continue
            self.bytes += len(r.content)
            if r.status_code >= 400 or len(r.content) > max_bytes:
                return r.status_code, None, str(r.url)
            return r.status_code, r.text, str(r.url)
        return last, None, url

    def throttled(self, url_or_host: str, threshold: int = 3) -> bool:
        """True once a store has asked us to slow down several times: optional requests are then skipped."""
        host = urlparse(url_or_host).netloc or url_or_host
        return self.limited.get(host, 0) >= threshold

    def stats(self) -> dict:
        return {"requests": self.requests, "mb": round(self.bytes / 1e6, 1), "statuses": dict(self.statuses),
                "secondsWaitedOnRateLimits": round(self.waited, 1)}

    async def close(self):
        await self.c.aclose()
