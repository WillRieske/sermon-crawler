"""Extractors for the Loud WordPress plugin's series and sermon pages (spec section 2)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

from selectolax.parser import HTMLParser, Node

# WordPress shows dates in the site's "Date Format" setting. Only formats that cannot be read
# two ways are listed: ``03/04/2025`` is never guessed (day first or month first), so it stays
# unparsed and the sermon takes the missing-date path instead of getting a wrong date.
SITE_DATE_FORMATS = (
    "%B %d, %Y",  # September 28, 2025 (WordPress "F j, Y")
    "%Y-%m-%d",  # 2025-09-28 (WordPress "Y-m-d")
    "%b %d, %Y",  # Sep 28, 2025 (WordPress "M j, Y")
    "%d %B %Y",  # 28 September 2025 (WordPress "j F Y")
    "%d %b %Y",  # 28 Sep 2025 (WordPress "j M Y")
)


def parse_site_date(text: str) -> dt.date:
    """Parse a date in one of ``SITE_DATE_FORMATS``; raise ValueError otherwise."""
    cleaned = " ".join(text.split())
    for date_format in SITE_DATE_FORMATS:
        try:
            return dt.datetime.strptime(cleaned, date_format).date()
        except ValueError:
            continue
    msg = f"unrecognized date {cleaned!r}"
    raise ValueError(msg)


def canonical_page_url(url: str) -> str:
    """Drop query and fragment and ensure a trailing slash, so URLs compare equal."""
    parts = urlsplit(url.strip())
    path = parts.path if parts.path.endswith("/") else f"{parts.path}/"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def strip_cache_buster(url: str) -> str:
    """Remove WordPress's ``_=N`` audio cache-buster; the rest of the URL stays byte for byte."""
    parts = urlsplit(url)
    kept = [part for part in parts.query.split("&") if part != "_" and not part.startswith("_=")]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(kept), parts.fragment))


@dataclass(frozen=True)
class SeriesItem:
    """One sermon listed on a series page.

    ``date`` is None when it cannot be parsed; ``unreadable_date`` then holds the text shown.
    """

    url: str
    date: dt.date | None
    unreadable_date: str | None = None


def parse_series_items(html: str, base_url: str = "") -> list[SeriesItem]:
    """List the sermons on a series page with their preached dates.

    Relative and protocol-relative links resolve against ``base_url``.
    """
    items: list[SeriesItem] = []
    for node in HTMLParser(html).css(".loud_sermons_item_title"):
        link = node.css_first("h3 a")
        href = ((link.attributes.get("href") if link is not None else None) or "").strip()
        if not href or href.startswith("#"):
            continue
        date: dt.date | None = None
        unreadable: str | None = None
        date_node = node.css_first(".loud_sermons_item_date")
        if date_node is not None:
            try:
                date = parse_site_date(date_node.text())
            except ValueError:
                unreadable = " ".join(date_node.text().split())
        items.append(SeriesItem(canonical_page_url(urljoin(base_url, href)), date, unreadable))
    return items


def parse_sermon_page_date(html: str) -> dt.date:
    """Read the date a sermon page displays; raise ValueError if it has none."""
    node = HTMLParser(html).css_first(".loud_sermon_date")
    if node is None:
        msg = "no .loud_sermon_date element on the page"
        raise ValueError(msg)
    return parse_site_date(node.text())


_AUDIO_SELECTORS = ("audio source[type='audio/mpeg']", "audio source", "audio")


def _first_audio_src(scope: HTMLParser | Node) -> str | None:
    """The first non-empty ``src`` under ``scope``, trying the likeliest selector first."""
    for selector in _AUDIO_SELECTORS:
        for node in scope.css(selector):
            src = node.attributes.get("src")
            if src:
                return src
    return None


def parse_audio_url(html: str, base_url: str = "") -> str | None:
    """Return the sermon's mp3 URL without its cache-buster, or None if there is no audio.

    The player in ``.loud_sermon_audio`` wins; the whole page is searched only when the page
    has no such block, so a sidebar player never replaces the sermon's own. Relative and
    protocol-relative URLs resolve against ``base_url``.
    """
    tree = HTMLParser(html)
    block = tree.css_first(".loud_sermon_audio")
    src = _first_audio_src(block if block is not None else tree)
    return urljoin(base_url, strip_cache_buster(src)) if src else None
