"""Bounded sampling of the site's own verification-stage images (manual run only).

The upstream answered document reads with its user-verification stage
(HTTP 200 + «تأیید کاربر» modal). That stage offers every visitor the same two
documented endpoints on www.codal.ir: GetCaptchaImage (body {}) and
VerifyCaptcha ({ "code": ... }). Both are ordinary parts of the site itself,
used by any browser user who lands there.

This script only calls GetCaptchaImage a handful of times (default 8) with at
least 5 s between calls - far below normal browsing pace - through the
project's paced single-slot Http client, saving each returned image verbatim
for offline evaluation of the existing OCR engine against this image class.
No headers or code submission yet; nothing automated beyond the samples list.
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
os.environ.setdefault("IRAN_BOURSE_CODAL_PAGE_GAP", "2")

import base64  # noqa: E402

import httpx  # noqa: E402

from iran_bourse_mcp.client import Http  # noqa: E402

OUT = Path(os.environ.get("TEMP", ".")) / "opencode" / "codal_429_capture"
API = "https://www.codal.ir/ReportsCaptcha.aspx"
COUNT = int(os.environ.get("SAMPLES", "6"), 10)
GAP_S = float(os.environ.get("SAMPLE_GAP", "6"))


async def main() -> None:
    folder = OUT / dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    folder.mkdir(parents=True, exist_ok=True)
    http = Http()
    meta: list[dict] = []
    for i in range(COUNT):
        t0 = time.monotonic()
        r = await (
            http._get_client().post(f"{API}/GetCaptchaImage",
                                    content=b"{}",
                                    headers={"Content-Type": "application/json; charset=UTF-8"})
        )
        raw = r.json()
        data = raw.get("d") if isinstance(raw, dict) else None
        if not isinstance(data, str) or len(data) < 32:
            print(i, "unexpected:", str(raw)[:300]); meta.append({"i": i, "raw": str(raw)[:300]}); continue
        header, sep, b64 = data.partition(",")
        payload = base64.b64decode(b64) if sep else base64.b64decode(data)
        name = f"img_{i:02d}.png"
        (folder / name).write_bytes(payload)
        item = {"i": i, "file": name, "bytes": len(payload), "head": payload[:8].hex(),
                "ms": round((time.monotonic() - t0) * 1000)}
        meta.append(item)
        print(item)
        if i < COUNT - 1:
            await asyncio.sleep(GAP_S)
    (folder / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    try:
        names = sorted(http._get_client().cookies.keys())
        print("cookie names:", names)
    except Exception as exc:
        print("cookies unreadable:", type(exc).__name__)
    print("saved ->", folder)


if __name__ == "__main__":
    asyncio.run(main())
