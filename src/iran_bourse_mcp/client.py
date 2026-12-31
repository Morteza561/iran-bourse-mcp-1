"""Async HTTP client with retries, a small TTL cache and a concurrency limit."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import OrderedDict
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import codal_limit
from .metrics import request_started
from .pacing import Pacer, official, retry_seconds

# httpx logs every request at INFO, which would drown MCP/stdio and CLI output.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

RETRY_STATUS = {403, 408, 425, 429, 502, 503, 504}
RATE_LIMIT_COOLDOWN = 60.0  # seconds a host that answered HTTP 429 is left alone, so optional calls fail fast instead of piling up

NETWORK_HINT = (
    "TSETMC and Codal mostly serve Iranian IP addresses. Run this server on a machine in Iran "
    "(not behind a foreign VPN), or set IRAN_BOURSE_PROXY to an in-Iran proxy."
)


class UpstreamError(RuntimeError):
    """The upstream server could not give us usable data."""

    def __init__(self, message: str, *, status: int | None = None, url: str | None = None,
                 reason: str | None = None, retry_after: int = 0):
        super().__init__(message)
        self.status = status
        self.url = url
        self.reason = reason
        self.retry_after = retry_after


class NotAvailable(UpstreamError):
    """The endpoint answered with a structural error (HTTP 500/404) for this input."""


class Http:
    def __init__(
        self,
        *,
        timeout: float | None = None,
        concurrency: int = 6,
        proxy: str | None = None,
        max_cache_entries: int = 96,
        max_cache_bytes: int = 48 * 1024 * 1024,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._timeout = timeout or float(os.environ.get("IRAN_BOURSE_TIMEOUT", "45"))
        self._proxy = proxy or os.environ.get("IRAN_BOURSE_PROXY") or None
        self._sem = asyncio.Semaphore(concurrency)
        self.codal = Pacer()
        self._cache: OrderedDict[str, tuple[float, Any, int]] = OrderedDict()
        self._cache_bytes = 0
        self._cooldown: dict[str, float] = {}  # host -> monotonic time until which it is rate-limiting us
        self._max_cache = max_cache_entries
        self._max_cache_bytes = max_cache_bytes
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            kwargs: dict[str, Any] = {
                "headers": {
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json, text/plain, */*",
                    "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.5",
                },
                "timeout": httpx.Timeout(self._timeout, connect=15.0),
                "follow_redirects": True,
                "event_hooks": {"request": [self.codal.before, request_started], "response": [self.codal.headers]},
            }
            if self._transport is not None:
                kwargs["transport"] = self._transport
            elif self._proxy:
                kwargs["proxy"] = self._proxy
            self._client = httpx.AsyncClient(**kwargs)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _cache_get(self, key: str) -> Any | None:
        hit = self._cache.get(key)
        if hit is None:
            return None
        expires, data, _size = hit
        if expires < time.monotonic():
            self._evict(key)
            return None
        self._cache.move_to_end(key)
        return data

    def _evict(self, key: str) -> None:
        entry = self._cache.pop(key, None)
        if entry is not None:
            self._cache_bytes -= entry[2]

    def _cache_put(self, key: str, data: Any, ttl: float, size: int = 0) -> None:
        """Cache with both an entry cap and a byte budget (a day of ticks is megabytes of JSON)."""
        if ttl <= 0 or size > self._max_cache_bytes // 2:
            return
        self._evict(key)
        self._cache[key] = (time.monotonic() + ttl, data, size)
        self._cache_bytes += size
        while len(self._cache) > self._max_cache or self._cache_bytes > self._max_cache_bytes:
            oldest = next(iter(self._cache))
            self._evict(oldest)

    async def get(self, url: str, *, ttl: float = 0.0, retries: int = 4, as_json: bool = True) -> Any:
        return await self._request("GET", url, None, ttl=ttl, retries=retries, as_json=as_json)

    async def _request(self, method: str, url: str, payload: Any, *, ttl: float, retries: int, as_json: bool, redirects: bool = True) -> Any:
        body = None if payload is None else json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        key = f"{'j' if as_json else 't'}:{url}" if method == "GET" else f"j:{method}:{url}#{body}"
        cached = self._cache_get(key) if redirects else None
        if cached is not None:
            return cached

        host = urlsplit(url).netloc
        waiting = self._cooldown.get(host, 0.0) - time.monotonic()
        if waiting > 0:
            raise UpstreamError(
                f"{host} is rate-limiting this client (HTTP 429). Not asking again for about {int(waiting) + 1} s; "
                "retry later and avoid parallel requests.",
                status=429,
                url=url,
            )

        client = self._get_client()
        last_error: Exception | None = None
        for attempt in range(retries):
            try:
                async with self._sem:
                    if method == "POST" and body is not None:  # the ASMX services want a JSON body with this exact content type
                        response = await client.post(url, content=body.encode("utf-8"), headers={"Content-Type": "application/json; charset=utf-8"})
                    else:
                        response = await client.get(url, follow_redirects=redirects)
                        if not redirects and response.is_redirect:
                            query = urlsplit(url).query
                            suffix = query.split("&")[0]
                            if "&sheetId=" in query:
                                suffix += "&SheetId=" + query.split("&sheetId=")[1]
                            allowed = {f"/Reports/{route}.aspx?{suffix}" for route in ("MonthlyActivity", "InterimStatement")}
                            location = response.headers.get("location")
                            if location in allowed:
                                response = await client.get("https://www.codal.ir" + location, follow_redirects=False)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if official(host):
                    self.codal.outcome(host, type(exc).__name__)
                last_error = exc
                await asyncio.sleep(0.5 * (2**attempt))
                continue

            status = response.status_code
            if official(host) and (status in (403,429) or (status>=400 and response.headers.get("retry-after"))):
                raise UpstreamError(f"Codal HTTP {status} from {host}", status=status,
                                    reason=f"http_{status}", retry_after=retry_seconds(response.headers.get("retry-after")) or 0)
            if status == 200:
                try:
                    data = self._decode(response, as_json, url)
                except UpstreamError:
                    if official(host):
                        if codal_limit.page_looks_like_captcha(response.text):
                            self.codal.outcome(host,"captcha",300)
                            raise UpstreamError("Codal search CAPTCHA", status=429, reason="captcha",retry_after=300) from None
                        self.codal.outcome(host,"invalid_json")
                    raise
                if official(host) and as_json:
                    if isinstance(data,dict) and data.get("IsAttacker"):
                        self.codal.outcome(host,"search_denied",300)
                        raise UpstreamError("Codal refused search",status=403,reason="search_denied",retry_after=300)
                    self.codal.outcome(host,"valid")
                self._cache_put(key, data, ttl, len(response.content))
                return data
            if status == 204:
                self._cache_put(key, None, ttl)
                return None
            if status in RETRY_STATUS:
                last_error = UpstreamError(f"HTTP {status}", status=status, url=url)
                await asyncio.sleep(0.6 * (2**attempt))
                continue
            if status in (400, 404, 500):
                if status == 500 and attempt == 0 and retries > 1:
                    await asyncio.sleep(0.4)
                    continue
                raise NotAvailable(
                    f"HTTP {status} from {url} (usually: not applicable to this instrument type "
                    "or date, or the endpoint changed)",
                    status=status,
                    url=url,
                )
            raise UpstreamError(f"HTTP {status} from {url}", status=status, url=url)

        if isinstance(last_error, UpstreamError) and last_error.status == 429:
            self._cooldown[host] = time.monotonic() + RATE_LIMIT_COOLDOWN
            raise UpstreamError(
                f"Rate-limited by {host} (HTTP 429) after {retries} tries. Wait a minute or two and avoid parallel requests; "
                "this is a request-rate limit, not an Iranian-IP problem.",
                status=429,
                url=url,
            )
        if isinstance(last_error, UpstreamError) and last_error.status == 403:
            raise UpstreamError(f"HTTP 403 from {url}. {NETWORK_HINT}", status=403, url=url)
        if isinstance(last_error, UpstreamError) and last_error.status and last_error.status >= 500:
            raise UpstreamError(
                f"The exchange server answered HTTP {last_error.status} for {url} after {retries} tries. "
                "It is sometimes overloaded; try again in a few seconds.",
                status=last_error.status,
                url=url,
            )
        raise UpstreamError(
            f"Could not reach {url}: {last_error!s}. {NETWORK_HINT}",
            status=getattr(last_error, "status", None),
            url=url,
        )

    @staticmethod
    def _decode(response: httpx.Response, as_json: bool, url: str) -> Any:
        if not as_json:
            return response.text
        try:
            return response.json()
        except (json.JSONDecodeError, ValueError) as exc:
            snippet = response.text[:120].replace("\n", " ")
            raise UpstreamError(
                f"Expected JSON from {url} but got: {snippet!r}", status=200, url=url
            ) from exc

    async def get_json(self, url: str, *, ttl: float = 0.0, retries: int = 4) -> Any:
        return await self.get(url, ttl=ttl, retries=retries, as_json=True)

    async def get_text(self, url: str, *, ttl: float = 0.0, retries: int = 4) -> str:
        return await self.get(url, ttl=ttl, retries=retries, as_json=False)

    async def direct_text(self, url: str) -> str:
        return await self._request("GET", url, None, ttl=0, retries=1, as_json=False, redirects=False)

    async def post_json(self, url: str, payload: Any, *, ttl: float = 0.0, retries: int = 4) -> Any:
        """POST a JSON body and read a JSON answer (read-only lookups on services that take their arguments as a body)."""
        return await self._request("POST", url, payload, ttl=ttl, retries=retries, as_json=True)
