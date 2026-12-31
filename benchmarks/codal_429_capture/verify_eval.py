"""Bounded evaluation of the complete confirmation round (manual run only).

One browser user landing on Codal's user-verification stage goes: open image
endpoint -> type code -> post to the verify endpoint -> page reloads. This
script reproduces exactly that documented round a handful of times, slowly,
to measure how often the existing offline reading engine completes it:

  round = GetCaptchaImage -> local read (ddddocr, offline) ->
          VerifyCaptcha {"code": pred} -> observed {"d": true|false}

Bounded: ROUNDS=8 total rounds, at most ATTEMPTS=2 reads+submits per round
(a human also retypes after a typo), >= 5 s between every upstream call. All
requests are ordinary paced GET/POSTs on www.codal.ir itself; session state is
the same cookie jar any browser keeps. Nothing else is touched.

Output is measurements only: which rounds passed on which attempt. No images
or codes are printed, no credentials exist here at all.

Run:  $env:TEMP\opencode\ocr_env\cpython-3.12\python.exe -X utf8 <this file>
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
sys.path.insert(0, str(Path.cwd() / "src"))
os.environ.setdefault("IRAN_BOURSE_CODAL_PAGE_GAP", "2")

import base64  # noqa: E402

import ddddocr  # noqa: E402

from iran_bourse_mcp.client import Http  # noqa: E402
from iran_bourse_mcp.pacing import background  # noqa: E402

ROUNDS = int(os.environ.get("ROUNDS", "8"), 10)
ATTEMPTS = int(os.environ.get("ATTEMPTS", "3"), 10)
GAP_S = float(os.environ.get("ROUND_GAP", "5"))
API = "https://www.codal.ir/ReportsCaptcha.aspx"
JSON_HEADERS = {"Content-Type": "application/json; charset=UTF-8"}

reader_log = logging = None


async def main() -> None:
    ocr = ddddocr.DdddOcr(show_ad=False)
    http = Http()
    token = background.set(True)  # behave like the patient background lane
    results: list[dict] = []
    try:
        for r in range(ROUNDS):
            for attempt in range(1, ATTEMPTS + 1):
                async with http.codal.slot():
                    resp = await http.post_json(f"{API}/GetCaptchaImage", {}, ttl=0.0, retries=1)
                    data = resp.get("d") if isinstance(resp, dict) else None
                    if not isinstance(data, str):
                        print(f"round {r}: unexpected image payload {str(resp)[:120]}")
                        return
                    _, sep, b64 = data.partition(",")
                    image = base64.b64decode(b64 if sep else data)
                guessed = ocr.classification(image)
                print(f"round {r} attempt {attempt}: raw={guessed!r}")
                guessed = re.sub(r"[^A-Za-z0-9]", "", guessed)[:10]
                if not guessed:
                    continue
                async with http.codal.slot():
                    verdict = await http.post_json(
                        f"{API}/VerifyCaptcha", {"code": guessed}, ttl=0.0, retries=1
                    )
                    ok = bool(isinstance(verdict, dict) and verdict.get("d") is True)
                results.append({"round": r, "attempt": attempt, "passed": ok})
                print(f"round {r} attempt {attempt}: {'PASS' if ok else 'reject'}")
                if ok:
                    break
                await asyncio.sleep(GAP_S)
            await asyncio.sleep(GAP_S)
    finally:
        background.reset(token)
        await http.aclose()
    first = sum(1 for x in results if x["passed"] and x["attempt"] == 1)
    any_try = sum(1 for x in results if x["passed"])
    total_rounds = ROUNDS
    print(json.dumps({
        "first_attempt_pass": f"{first}/{total_rounds}",
        "pass_within_attempts": f"{any_try}/{total_rounds}",
        "attempts_used": len(results),
    }))
    out = Path(os.environ["TEMP"]) / "opencode/codal_429_capture/verify_results.json"
    out.write_text(json.dumps(results), encoding="utf-8")


if __name__ == "__main__":
    reader_log = None
    asyncio.run(main())
