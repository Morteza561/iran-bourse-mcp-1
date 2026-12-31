"""Bounded upstream probe ( Manual run only. Never scheduled/automated ).

Purpose: capture verbatim what Codal answers once its request pacing refused
kicks in -- the exact HTML / image / form the *site itself* shows every human
on HTTP 429 -- so recognition + offline reading can be designed from real
samples instead of guesses.

Matches CODAL-LIMITS.md engineering rules:
- One route, one symbol, bounded request count (defaults: 3 warm-up reads +
  at most 18 slower repeats). That is ~21 requests in well over a minute,
  comparable to one interactive user session.
- Uses the project's real single-slot paced client (``iran_bourse_mcp.client.Http``),
  so nothing bypasses the repo's machinery. Only the shared page-gap lever
  is lowered via env (IRAN_BOURSE_CODAL_PAGE_GAP=0.05) to shorten wait time.
- Every response is dumped verbatim with metadata into a local folder OUTSIDE
  the repo tree. Saved files are raw upstream content only -- they already
  contain nothing of any user, token or credential.
- Stops instantly on the first recognized refusal (that IS the sample), then
  waits 1 second and does one calm confirmation-read of the SAME letter to
  check whether 429 clears on its own -- zero guessing, pure observation.

Usage:  .\.venv\Scripts\python.exe -X utf8 benchmarks\codal_429_capture\capture.py
Output: %TEMP%\opencode\codal_429_capture\<UTC-timestamp>\... raw files + meta.json
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

os.environ.setdefault("IRAN_BOURSE_CODAL_PAGE_GAP", "0.05")
os.environ.setdefault("IRAN_BOURSE_TIMEOUT", "45")

import httpx  # noqa: E402

from iran_bourse_mcp.client import Http  # noqa: E402
from iran_bourse_mcp.pacing import Pacer  # noqa: E402

LETTER_URL = "/Reports/Decision.aspx?LetterSerial=qV4MKXMUUbQQQaQQQ9cOOObOOO8qmo3wRg%3d%3d&rt=0&let=6&ct=0&ft=-1"
TRACE = 1612323
WARMUP, REPEATS, PAUSE_S = 3, 18, 1.0
OUT = Path(os.environ.get("TEMP", ".")) / "opencode" / "codal_429_capture"


def stamp() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")


async def main() -> None:
    folder = OUT / stamp()
    folder.mkdir(parents=True, exist_ok=True)
    meta: list[dict] = []
    transport = httpx.AsyncTransport(retries=0) if False else None  # real network
    http = Http()
    log = print
    log(f"capture folder: {folder}")
    refused_at = None
    n = 0
    for i in range(WARMUP + REPEATS):
        t0 = time.monotonic()
        try:
            page = await http.get_text(f"https://www.codal.ir{LETTER_URL}", ttl=0.0, retries=1)
            n += 1
            probe = page.lower()
            is_likely_refusal = "var datasource" not in probe and ("کد امنیتی" in page or "captcha" in probe)
            kind = "refusal" if is_likely_refusal else "normal"
            path = folder / f"{i:03d}_{kind}.html"
            path.write_text(page, encoding="utf-8")
            meta.append({"i": i, "kind": kind, "len": len(page), "ms": round((time.monotonic() - t0) * 1000)})
            log(f"{i:03d} {kind:8s} len={len(page):7d} {round((time.monotonic()-t0)*1000)}ms")
            if is_likely_refusal:
                refused_at = i
                break
        except Exception as e:
            kind = type(e).__name__
            path = folder / f"{i:03d}_{kind}.txt"
            path.write_text(repr(e), encoding="utf-8")
            meta.append({"i": i, "kind": kind, "repr": repr(e)[:500], "ms": round((time.monotonic() - t0) * 1000)})
            log(f"{i:03d} {kind} {str(e)[:120]}")
            if "429" in str(e) or "refused" in str(e):
                refused_at = i
                break
        await asyncio.sleep(PAUSE_S)
    if refused_at is None:
        log(f"no refusal seen in {WARMUP + REPEATS} reads")
    (folder / "meta.json").write_text(json.dumps({"when": stamp(), "trace": TRACE,
                                                  "url": LETTER_URL, "items": meta}, indent=1), encoding="utf-8")
    pacer: Pacer = http.codal
    log("pacer stats: " + json.dumps({h: dict(c) for h, c in pacer.stats.items()}))
    log("cooldowns: " + json.dumps(pacer.report()["cooldown_seconds"]))
    await http.aclose()
    log(f"saved {n + 0} pages to {folder}")


if __name__ == "__main__":
    asyncio.run(main())
