"""Extractors for the Loud WordPress plugin's series and sermon pages (spec section 2)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from selectolax.parser import HTMLParser

SITE_DATE_FORMAT = "%B %d, %Y"


def parse_site_date(text: str) -> dt.date:
    """Parse the site's ``September 28, 2025`` dates; raise ValueError otherwise."""
    return dt.datetime.strptime(" ".join(text.split()), SITE_DATE_FORMAT).date()


def canonical_page_url(url: str) -> str:
    """Drop query and fragment and ensure a trailing slash, so URLs compare equal."""
    parts = urlsplit(url.strip())
    path = parts.path if parts.path.endswith("/") else f"{parts.path}/"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def strip_cache_buster(url: str) -> str:
    """Remove WordPress's ``_=N`` audio cache-buster, keeping other query parameters."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "_"]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


@dataclass(frozen=True)
class SeriesItem:
    """One sermon listed on a series page; ``date`` is None when it cannot be parsed."""

    url: str
    date: dt.date | None


def parse_series_items(html: str) -> list[SeriesItem]:
    """List the sermons on a series page with their preached dates."""
    items: list[SeriesItem] = []
    for node in HTMLParser(html).css(".loud_sermons_item_title"):
        link = node.css_first("h3 a")
        href = link.attributes.get("href") if link is not None else None
        if not href:
            continue
        date: dt.date | None = None
        date_node = node.css_first(".loud_sermons_item_date")
        if date_node is not None:
            try:
                date = parse_site_date(date_node.text())
            except ValueError:
                date = None
        items.append(SeriesItem(canonical_page_url(href), date))
    return items


def parse_sermon_page_date(html: str) -> dt.date:
    """Read the date a sermon page displays; raise ValueError if it has none."""
    node = HTMLParser(html).css_first(".loud_sermon_date")
    if node is None:
        msg = "no .loud_sermon_date element on the page"
        raise ValueError(msg)
    return parse_site_date(node.text())


def parse_audio_url(html: str) -> str | None:
    """Return the sermon's mp3 URL without its cache-buster, or None if there is no audio."""
    tree = HTMLParser(html)
    for selector in ("audio source[type='audio/mpeg']", "audio source", "audio"):
        node = tree.css_first(selector)
        src = node.attributes.get("src") if node is not None else None
        if src:
            return strip_cache_buster(src)
    return None
