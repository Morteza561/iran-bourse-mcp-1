"""One admission queue for Codal, including HTTPX redirect hops and background reads."""

import asyncio
import logging
import os
import time
from collections import Counter, defaultdict, deque
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import timezone
from email.utils import parsedate_to_datetime
from math import ceil

from .dates import TEHRAN_UTC_OFFSET, tehran_now

background = ContextVar("codal_background", default=False)
log = logging.getLogger(__name__)


def retry_seconds(value):
    if not value:
        return None
    try:
        if value.strip().isascii() and value.strip().isdigit():
            return min(int(value), 2147483647)
        dt = parsedate_to_datetime(value)
        now = tehran_now().replace(tzinfo=timezone(TEHRAN_UTC_OFFSET))
        return max(0, ceil((dt - now).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return None


def official(host):
    return host == "codal.ir" or host.endswith(".codal.ir")


class Pacer:
    def __init__(self):
        self.base = max(0, float(os.getenv("IRAN_BOURSE_CODAL_PAGE_GAP", "1.5")))
        self.queue = asyncio.Condition()
        self.busy = False
        self.interactive = 0
        self.last = 0
        self.until = {}
        self._challenge_until = {}
        self.factor = 1
        self.streak = 0
        self.stats = defaultdict(Counter)
        self.recent = deque(maxlen=50)

    @asynccontextmanager
    async def slot(self):
        fg = not background.get()
        async with self.queue:
            self.interactive += fg
            try:
                await self.queue.wait_for(lambda: not self.busy and (fg or not self.interactive))
                self.busy = True
            finally:
                self.interactive -= fg
                self.queue.notify_all()
        try:
            yield
        finally:
            async with self.queue:
                self.busy = False
                self.queue.notify_all()

    async def before(self, request):
        from .client import UpstreamError

        host = request.url.host
        if not official(host):
            return
        wait = self._deadline(host) - time.monotonic()
        if wait > 0:
            raise UpstreamError(
                f"{host} cooldown for {ceil(wait)} s",
                status=429,
                reason="cooldown",
                retry_after=ceil(wait),
            )
        gap = self.last + self.base * self.factor - time.monotonic()
        if gap > 0:
            await asyncio.sleep(gap)
        self.last = time.monotonic()
        self.stats[host]["requests"] += 1
        self.stats[host]["background" if background.get() else "interactive"] += 1

    def _deadline(self, host):
        return max(self.until.get(host, 0), self._challenge_until.get(host, 0))

    def clear_pause(self, *hosts):
        # A session verification cannot cancel an upstream rate limit.
        for host in hosts:
            self._challenge_until.pop(host, None)

    def outcome(self, host, reason, delay=0):
        self.stats[host][reason] += 1
        self.recent.append(reason == "valid")
        if delay:
            deadlines = self._challenge_until if reason == "captcha" else self.until
            deadlines[host] = max(deadlines.get(host, 0), time.monotonic() + delay)
            self.factor = min(8, self.factor * 2)
            self.streak = 0
        elif reason == "valid":
            self.streak += 1
            if self.streak >= 20:
                self.factor = max(1, self.factor / 2)
                self.streak = 0
        else:
            self.streak = 0
            if len(self.recent) >= 10 and sum(self.recent) / len(self.recent) < 0.8:
                self.factor = max(self.factor, 2)
        if reason != "valid":
            log.warning("codal host=%s outcome=%s pause_s=%d", host, reason, delay)

    async def headers(self, response):
        host = response.request.url.host
        if not official(host):
            return
        status = response.status_code
        retry = retry_seconds(response.headers.get("retry-after"))
        mime = response.headers.get("content-type", "").split(";")[0][:64]
        self.stats[host][f"http_{status}"] += 1
        log.info(
            "codal host=%s http=%d type=%s retry_after_s=%s background=%s",
            host,
            status,
            mime,
            retry,
            background.get(),
        )
        if status >= 400:
            self.outcome(
                host,
                "rate_limit" if status == 429 else "http_error",
                max(60, retry or 0) if status == 429 else retry or 0,
            )

    def report(self):
        now = time.monotonic()
        return {
            "hosts": {h: dict(c) for h, c in self.stats.items()},
            "gap_seconds": self.base * self.factor,
            "recent_outcomes": len(self.recent),
            "valid_pct": round(sum(self.recent) * 100 / len(self.recent), 1)
            if self.recent
            else None,
            "cooldown_seconds": {
                h: ceil(self._deadline(h) - now)
                for h in self.until.keys() | self._challenge_until.keys()
                if self._deadline(h) > now
            },
        }
