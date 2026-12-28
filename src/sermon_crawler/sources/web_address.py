"""One validator for the addresses of church sites, whether typed or read from the config."""

from __future__ import annotations

import unicodedata
from urllib.parse import urlsplit

import httpx


def check_web_address(text: str, *, bare: bool) -> None:
    """Raise ValueError unless ``text`` is an http(s) address httpx can really request.

    Args:
        text: The address as written, with no whitespace or control characters.
        bare: Also refuse a query or fragment (even an empty ``?`` or ``#``), as the site's
            base address must be only a site.

    Raises:
        ValueError: ``text`` is not usable; the message finishes "it ..." (``text`` is not in it).

    """
    if any(char.isspace() or unicodedata.category(char) == "Cc" for char in text):
        msg = "has a space or control character"
        raise ValueError(msg)
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 -- raises ValueError for a port that is not a number in range
    except ValueError:
        msg = "has a port that is not a number in range"
        raise ValueError(msg) from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        msg = "is not an http or https address"
        raise ValueError(msg)
    if "@" in parts.netloc:
        msg = "has a user name or password; leave it out of the address"
        raise ValueError(msg)
    if bare and ("?" in text or "#" in text):
        msg = "has a query or fragment; give only the site's address"
        raise ValueError(msg)
    try:
        httpx.Request("GET", text)
    except (httpx.InvalidURL, UnicodeError):
        msg = "is not an address a web request can use"
        raise ValueError(msg) from None
