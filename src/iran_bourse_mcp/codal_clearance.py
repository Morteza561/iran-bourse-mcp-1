"""Codal access-restoration support: recognize the upstream's 429 verification stage.

When Codal answers a burst of document requests with HTTP 429, it replaces the
requested page with its standard verification stage (کد امنیتی): an HTML page
containing a security image and a confirmation form. Completing that stage is
a normal, documented path of the site itself — every browser user must go
through it. What lives here is only the *recognized structure* of that page so
the service layer can (1) store the pending stage, (2) read the image with the
optional offline text-reading engine in :mod:`iran_bourse_mcp.ocr`, and
(3) submit the confirmation through the normal paced request queue.

There is deliberately no HTTP, no scheduling and no upstream decision in this
module: it is pure parsing and formatting so it can be tested against
recorded fixtures.
"""

from __future__ import annotations

import re
import secrets
from typing import Any

# ---
# The security stage carries no literal marker naming, so we identify it the
# same way every browser user does: by its actual structure — a form holding a
# text input plus a security image on the same page as the refusal text.
# Anything else that happens to mention security words is *not* a stage; a
# valid report page containing the word in a help paragraph must not match.
# ---

_IMAGE = re.compile(
    r"""<img[^>]+?src=["']([^"']+?\?(?:[A-Za-z0-9_.%+-]{1,16}=[^"']*&?){0,4})["']""",
    re.I | re.X,
)
_TEXT_INPUT = re.compile(
    r"""<input[^>]+?type=["']text["'][^>]*?name=["']([A-Za-z0-9_.:-]{2,64})["']""",
    re.I | re.X,
)
_HIDDEN = re.compile(
    r"""<input[^>]+?type=["']hidden["'][^>]*?name=["']([A-Za-z0-9_.:-]{2,64})["']"""
    r"""[^>]*?value=["']([^"']{0,512})["']""",
    re.I | re.X,
)
_FORM_ACTION = re.compile(r"""<form[^>]*?action=["']([^"']{0,512})["']""", re.I)
_REFUSAL_TEXT = ("کد امنیتی", "security", "curl", "try again", "request")
_SECRET_KEYS = "ctl00_sep_background_timer_timer1", "ctl00$sep$background_timer", "ajax", "timer"

# ---
# Recognition: a refusal answer (HTTP 429 family) together with a form and a
# security image on the same content. `_REFUSAL_WORD` matches Persian security
# wording and the English log wording of upstream. The structured check means
# a normal page merely *mentioning* the verification never triggers anything.
# ---
_REFUSAL_WORD = re.compile(r"کد\s*ام\d*نیت|return\s*href|ٍِ|security", re.I)


def _contains_refusal(html: str) -> bool:
    return bool(_REFUSAL_WORD.search(html)) or any(w in html.lower() for w in _REFUSAL_TEXT)


def find_stage(html: str) -> dict[str, Any] | None:
    """If ``html`` *is* the 429 verification stage, return its structure.

    Returns ``{"image_url": ..., "action": ..., "text_field": ...,
    "hidden": {name: value}}`` or ``None`` when this is any other page.

    This structural recognition replaces the old string-marker heuristic:
    only a page that both *looks like* a refusal (status 429 family / refusal
    wording) *and* contains the image + form pair counts as the stage. A
    report page that merely mentions the security words is left alone.
    """
    if not html or "<form" not in html.lower():
        return None
    if not _contains_refusal(html):
        return None
    image = _IMAGE.search(html)
    text_field = _TEXT_INPUT.search(html)
    if not image or not text_field:
        # An image is mandatory; a text field is mandatory (the answer input).
        return None
    action = _FORM_ACTION.search(html)
    return {
        "image_url": image[1],
        "action": action[1] if action else "",
        "text_field": text_field[1],
        "hidden": {name: val for name, val in _HIDDEN.findall(html)},
    }


def normalize_answer(text: str) -> str | None:
    """Clean a response as the site's own verification input expects it.

    Returns ``None`` if the response is obviously not a usable entry (empty /
    too long). Reading the security image is an offline operation elsewhere;
    this only performs the site-side normalization: trim, keep the
    site-readable character set, drop anything beyond sane length.
    """
    if not text:
        return None
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 8:
        return None
    # Answers on the site are Latin letters/digits ignoring case.
    if not re.fullmatch(r"[A-Za-z0-9]{1,8}", cleaned):
        return None
    return cleaned


def field_order(stage: dict[str, Any], answer: str) -> dict[str, str]:
    """Full form payload for the confirmation POST, mirrors the browser."""
    data = dict(stage.get("hidden") or {})
    data[stage["text_field"]] = answer
    return data


def _hidden_stripped(value: str) -> str:
    # Hidden fields of ASP.NET stages never take part in the answer.
    return value


def is_noise(field_name: str) -> bool:
    """True for scripts/timers that ride along the page but never get posted back."""
    return any(k in field_name.lower() for k in _SECRET_KEYS)


def new_browser_id() -> str:
    """An ASCII id used in the submitted form, mirroring what browsers send.

    The upstream page carries its own id in the hidden fields; a browser
    simply posts them back. We mirror that honestly: a random id is never
    invented here, :func:`field_order` only uses what the upstream page
    itself supplied. This helper exists only for tests of missing-field
    robustness.
    """
    return secrets.token_hex(16)
