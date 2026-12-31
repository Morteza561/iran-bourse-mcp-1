"""Isolated Codal limitation handler.

This package is the project's Codal captcha-clearance path. Other modules
should call only the names exported here.
"""

from .detect import bytes_look_like_captcha, page_looks_like_captcha
from .solve import clear_www_session, enabled

__all__ = [
    "bytes_look_like_captcha",
    "clear_www_session",
    "enabled",
    "page_looks_like_captcha",
]
