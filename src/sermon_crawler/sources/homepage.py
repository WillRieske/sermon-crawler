"""A church's homepage, and the slug and name proposed from it (extension spec 4.3)."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx
from selectolax.parser import HTMLParser

from sermon_crawler.clock import Clock
from sermon_crawler.domain.naming import sanitize_field
from sermon_crawler.http import request_with_retry
from sermon_crawler.sources.protocol import Homepage
from sermon_crawler.sources.web_address import check_web_address

_NOT_SLUG = re.compile(r"[^a-z0-9]+")


def normalize_url(text: str) -> str:
    """The address to fetch; ``https://`` is assumed when none is given (plan Decision 13).

    Raises:
        ValueError: ``text`` is not an http(s) address with a host.

    """
    text = text.strip()
    if "://" not in text:
        text = f"https://{text}"
    try:
        check_web_address(text, bare=False)
    except ValueError as exc:
        msg = f"{text!r} is not a web address: it {exc}"
        raise ValueError(msg) from None
    return text


async def fetch_homepage(url: str, client: httpx.AsyncClient, clock: Clock) -> Homepage:
    """GET ``url``, following redirects.

    Raises:
        httpx.HTTPError: the site is unreachable or answers with an error (E39).

    """
    response = await request_with_retry(client, "GET", url, clock=clock)
    return Homepage(url=str(response.url), html=response.text)


def propose_slug(url: str) -> str:
    """The host's first label without ``www.``: ``www.gracechurch.example`` -> ``gracechurch``."""
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    return _NOT_SLUG.sub("-", host.split(".")[0]).strip("-") or "church"


def propose_name(homepage: Homepage) -> str:
    """``og:site_name``, else ``<title>``, made folder-safe; else the host without ``www.``."""
    tree = HTMLParser(homepage.html)
    meta = tree.css_first('meta[property="og:site_name"]')
    title = tree.css_first("title")
    for candidate in (
        meta.attributes.get("content") if meta is not None else None,
        title.text() if title is not None else None,
    ):
        name = sanitize_field(candidate or "")
        if name:
            return name
    host = (urlsplit(homepage.url).hostname or "").removeprefix("www.")
    return sanitize_field(host) or "church"
