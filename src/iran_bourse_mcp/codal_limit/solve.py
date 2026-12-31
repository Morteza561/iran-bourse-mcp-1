"""Solve Codal's verification image with RapidOCR. Keep this module unchanged."""

from __future__ import annotations

import base64
import logging
import os
import re
from typing import TYPE_CHECKING, Any

from .detect import normalize_answer

if TYPE_CHECKING:
    from ..client import Http

_log = logging.getLogger(__name__)
REPORTS_CAPTCHA_PATH = "/ReportsCaptcha.aspx"
_RAPID = None
_RAPID_FAST = None


def enabled() -> bool:
    raw = os.environ.get("IRAN_BOURSE_CODAL_CLEARANCE", "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    try:
        import rapidocr  # noqa: F401
    except ImportError:
        return False
    return True


def max_attempts() -> int:
    try:
        n = int(os.environ.get("IRAN_BOURSE_CODAL_CLEARANCE_ATTEMPTS", "3"), 10)
    except ValueError:
        n = 3
    return max(1, min(5, n))


def _decode_image_payload(resp: Any) -> bytes | None:
    if not isinstance(resp, dict):
        return None
    data = resp.get("d")
    if not isinstance(data, str) or len(data) < 16:
        return None
    _, sep, b64 = data.partition(",")
    try:
        return base64.b64decode(b64 if sep else data)
    except (ValueError, TypeError):
        return None


def _rapid_read(engine, image: bytes) -> tuple[str, float]:
    result = engine(image, use_det=True, use_cls=False)
    raw = "".join(getattr(result, "txts", None) or ())
    scores = getattr(result, "scores", None) or ()
    return re.sub(r"[^A-Za-z0-9]", "", raw), float(scores[0]) if scores else 0.0


def read_code_local(image: bytes) -> str | None:
    global _RAPID, _RAPID_FAST
    try:
        from rapidocr import RapidOCR
    except ImportError:
        _log.warning("codal captcha: rapidocr not installed")
        return None
    if _RAPID is None:
        _RAPID = RapidOCR()
    if _RAPID_FAST is None:
        _RAPID_FAST = RapidOCR(params={"Det.limit_type": "max", "Det.limit_side_len": 320})
    cleaned, score = _rapid_read(_RAPID_FAST, image)
    if len(cleaned) != 7 or score < 0.98:
        cleaned, _score = _rapid_read(_RAPID, image)
    return normalize_answer(cleaned)


async def clear_www_session(http: Http, *, www_base: str) -> bool:
    if not enabled():
        return False
    api = f"{www_base.rstrip('/')}{REPORTS_CAPTCHA_PATH}"
    for attempt in range(1, max_attempts() + 1):
        resp = await http.post_json(f"{api}/GetCaptchaImage", {}, ttl=0.0, retries=1)
        image = _decode_image_payload(resp)
        if not image:
            _log.warning("codal captcha: round %s missing image payload", attempt)
            continue
        guess = read_code_local(image)
        if not guess:
            _log.warning("codal captcha: round %s no OCR guess", attempt)
            continue
        for code in (guess, guess.upper()):
            verdict = await http.post_json(f"{api}/VerifyCaptcha", {"code": code}, ttl=0.0, retries=1)
            if isinstance(verdict, dict) and verdict.get("d") is True:
                _log.info("codal captcha: attempt=%s ok=1", attempt)
                return True
        _log.info("codal captcha: attempt=%s ok=0", attempt)
    return False
