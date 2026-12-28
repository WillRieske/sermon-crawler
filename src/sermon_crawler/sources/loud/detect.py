"""Recognizing a Loud WordPress site (extension spec section 4.3)."""

from __future__ import annotations

import httpx

from sermon_crawler.clock import Clock
from sermon_crawler.http import request_with_retry
from sermon_crawler.sources.loud.options import NAME, LoudOptions
from sermon_crawler.sources.loud.source import API_PREFIX
from sermon_crawler.sources.protocol import Detection, Homepage, NotDetected

PROBE = f"{API_PREFIX}/loud_sermon"
_CHECK = f"GET {PROBE}?per_page=1"


async def detect(
    homepage: Homepage, client: httpx.AsyncClient, clock: Clock
) -> Detection | NotDetected:
    """A Loud site answers the plugin's REST endpoint with a JSON list, even an empty one."""
    url = f"{homepage.origin}{PROBE}"
    try:
        response = await request_with_retry(client, "GET", url, clock=clock, params={"per_page": 1})
    except httpx.HTTPStatusError as exc:
        return NotDetected(NAME, f"{_CHECK} answered HTTP {exc.response.status_code}")
    except httpx.HTTPError as exc:
        return NotDetected(NAME, f"{_CHECK} failed ({type(exc).__name__})")
    try:
        body = response.json()
    except ValueError:
        return NotDetected(NAME, f"{_CHECK} did not answer with JSON")
    if not isinstance(body, list):
        return NotDetected(NAME, f"{_CHECK} did not answer with a JSON list")
    return Detection(adapter=NAME, url=homepage.origin, options=LoudOptions())
