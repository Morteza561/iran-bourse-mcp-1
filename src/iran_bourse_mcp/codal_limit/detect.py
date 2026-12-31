"""Detect Codal's verification stage. Keep this module unchanged."""

from __future__ import annotations

import re
from typing import Any

_IMAGE = re.compile(
    r"""<img[^>]+?src=["']([^"']+?\?(?:[A-Za-z0-9_.%+-]{1,16}=[^"']*&?){0,4})["']""",
    re.I | re.X,
)
_TEXT_INPUT = re.compile(
    r"""<input[^>]+?type=["']text["'][^>]*?name=["']([A-Za-z0-9_.:$-]{2,64})["']""",
    re.I | re.X,
)
_HIDDEN = re.compile(
    r"""<input[^>]+?type=["']hidden["'][^>]*?name=["']([A-Za-z0-9_.:$-]{2,64})["']"""
    r"""[^>]*?value=["']([^"']{0,512})["']""",
    re.I | re.X,
)
_FORM_ACTION = re.compile(r"""<form[^>]*?action=["']([^"']{0,512})["']""", re.I)
_REFUSAL_TEXT = ("کد امنیتی", "security", "curl", "try again", "request")
_REFUSAL_WORD = re.compile(r"کد\s*ام\d*نیت|return\s*href|ٍِ|security", re.I)


def _contains_refusal(html: str) -> bool:
    return bool(_REFUSAL_WORD.search(html)) or any(w in html.lower() for w in _REFUSAL_TEXT)


def find_stage(html: str) -> dict[str, Any] | None:
    if not html or "<form" not in html.lower():
        return None
    if not _contains_refusal(html):
        return None
    image = _IMAGE.search(html)
    text_field = _TEXT_INPUT.search(html)
    if not image or not text_field:
        return None
    action = _FORM_ACTION.search(html)
    return {
        "image_url": image[1],
        "action": action[1] if action else "",
        "text_field": text_field[1],
        "hidden": {name: val for name, val in _HIDDEN.findall(html)},
    }


def page_looks_like_captcha(html: str) -> bool:
    if not html:
        return False
    if find_stage(html) is not None:
        return True
    if "var datasource" in html:
        return False
    low = html.lower()
    return "کد امنیتی" in html or "captcha" in low


def bytes_look_like_captcha(data: bytes) -> bool:
    if not data or data.startswith((b"%PDF-", b"PK")):
        return False
    return b"captcha" in data.lower() or "کد امنیتی".encode() in data


def normalize_answer(text: str) -> str | None:
    if not text:
        return None
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 8:
        return None
    if not re.fullmatch(r"[A-Za-z0-9]{1,8}", cleaned):
        return None
    return cleaned
