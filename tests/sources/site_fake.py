"""An in-memory Loud WordPress site, served through httpx.MockTransport."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

BASE = "https://grace.example.org"
API = "/wp-json/wp/v2/"
HOLD_SECONDS = 0.1


def series_page_html(items: list[tuple[str, str]]) -> str:
    blocks = "".join(
        '<div class="loud_sermons_item_title flex-auto">'
        f'<span class="loud_sermons_item_date block">{date}</span>'
        f'<h3><a href="{url}">Title</a></h3></div>'
        for url, date in items
    )
    return f"<html><body>{blocks}</body></html>"


def sermon_page_html(*, date: str | None = None, audio: str | None = None) -> str:
    parts: list[str] = []
    if date is not None:
        parts.append(f'<span class="loud_sermon_date inline-block">{date}</span>')
    if audio is not None:
        parts.append(
            '<audio class="wp-audio-shortcode">'
            f'<source type="audio/mpeg" src="{audio}?_=1"></audio>'
        )
    return "<html><body>" + "".join(parts) + "</body></html>"


def _endpoints() -> dict[str, list[dict[str, Any]]]:
    return {
        "loud_sermon": [],
        "loud_sermon_series": [],
        "loud_sermon_speaker": [],
        "loud_sermon_passage": [],
    }


@dataclass
class SiteFake:
    endpoints: dict[str, list[dict[str, Any]]] = field(default_factory=_endpoints)
    pages: dict[str, str] = field(default_factory=dict)
    failures: dict[str, int] = field(default_factory=dict)
    requests: list[str] = field(default_factory=list)
    api_queries: list[tuple[str, dict[str, str]]] = field(default_factory=list)
    overrides: dict[str, Callable[[httpx.Request], httpx.Response]] = field(default_factory=dict)
    send_total_pages: bool = True
    reject_out_of_range: bool = False  # answer HTTP 400 for a page past the end, like WordPress
    hold: int = 0
    in_flight: int = 0
    max_in_flight: int = 0

    def add_term(self, endpoint: str, id: int, name: str, slug: str, kind: str) -> None:
        link = f"{BASE}/sermons/{kind}/{slug}/"
        self.endpoints[endpoint].append({"id": id, "name": name, "slug": slug, "link": link})

    def add_sermon(
        self,
        id: int,
        slug: str,
        title: str,
        published: str,
        *,
        series: list[int],
        speaker: list[int],
        passage: list[int],
    ) -> None:
        self.endpoints["loud_sermon"].append(
            {
                "id": id,
                "slug": slug,
                "link": f"{BASE}/sermons/{slug}/",
                "date": published,
                "title": {"rendered": title},
                "loud_sermon_series": series,
                "loud_sermon_speaker": speaker,
                "loud_sermon_passage": passage,
            }
        )

    def list_series(self, slug: str, entries: list[tuple[str, str]]) -> None:
        urls = [(f"{BASE}/sermons/{sermon}/", date) for sermon, date in entries]
        self.pages[f"{BASE}/sermons/series/{slug}/"] = series_page_html(urls)

    def set_sermon_page(
        self, slug: str, *, date: str | None = None, audio: str | None = None
    ) -> None:
        self.pages[f"{BASE}/sermons/{slug}/"] = sermon_page_html(date=date, audio=audio)

    def fail(self, url: str, status: int) -> None:
        self.failures[url] = status

    async def handler(self, request: httpx.Request) -> httpx.Response:
        """Serve ``request``, recording the peak number of requests in flight at once."""
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.hold and not request.url.path.startswith(API):
                await self._park()
            return self._respond(request)
        finally:
            self.in_flight -= 1

    async def _park(self) -> None:
        """Hold a page request until ``hold`` requests overlap or ``HOLD_SECONDS`` pass.

        Without this every request finishes before the next starts, so a missing
        concurrency cap could never show up as more than one request in flight.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + HOLD_SECONDS
        while self.in_flight < self.hold and loop.time() < deadline:
            await asyncio.sleep(0.005)

    def _respond(self, request: httpx.Request) -> httpx.Response:
        url = f"{request.url.scheme}://{request.url.host}{request.url.path}"
        self.requests.append(url)
        if url in self.overrides:
            return self.overrides[url](request)
        if url in self.failures:
            return httpx.Response(self.failures[url])
        if request.url.path.startswith(API):
            items = self.endpoints[request.url.path.removeprefix(API)]
            per_page = int(request.url.params["per_page"])
            page = int(request.url.params["page"])
            self.api_queries.append(
                (request.url.path.removeprefix(API), dict(request.url.params.items()))
            )
            pages = max(1, math.ceil(len(items) / per_page))
            if self.reject_out_of_range and page > pages:
                return httpx.Response(400, json={"code": "rest_post_invalid_page_number"})
            headers = {"X-WP-Total": str(len(items))}
            if self.send_total_pages:
                headers["X-WP-TotalPages"] = str(pages)
            return httpx.Response(
                200, json=items[(page - 1) * per_page : page * per_page], headers=headers
            )
        if url in self.pages:
            return httpx.Response(200, text=self.pages[url])
        return httpx.Response(404)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


def standard_site() -> SiteFake:
    """Two series, three sermons; API publish dates deliberately differ from preached dates."""
    site = SiteFake()
    site.add_term("loud_sermon_series", 501, "Example Series One", "example-series-one", "series")
    site.add_term("loud_sermon_series", 503, "Romans", "romans", "series")
    site.add_term("loud_sermon_speaker", 31, "Example Pastor E", "example-pastor-e", "speaker")
    site.add_term("loud_sermon_speaker", 32, "Example Pastor F", "example-pastor-f", "speaker")
    site.add_term("loud_sermon_passage", 511, "John 3:16-21", "john-316-21", "passage")
    site.add_term("loud_sermon_passage", 512, "John 3:1-15", "john-31-15", "passage")
    site.add_term("loud_sermon_passage", 513, "Romans 5:1", "romans-51", "passage")
    site.add_sermon(
        10002,
        "example-sermon-thirty-six",
        "Example Sermon Thirty Six",
        "2025-09-29T09:00:00",
        series=[501],
        speaker=[31],
        passage=[511],
    )
    site.add_sermon(
        10500,
        "example-sermon-twenty",
        "Example Sermon Twenty",
        "2025-09-22T09:00:00",
        series=[501],
        speaker=[31],
        passage=[512],
    )
    site.add_sermon(
        9000,
        "example-sermon-fifty",
        "Example &#8211; Sermon Fifty",
        "2024-03-11T09:00:00",
        series=[503],
        speaker=[32],
        passage=[513],
    )
    site.list_series(
        "example-series-one",
        [
            ("example-sermon-thirty-six", "September 28, 2025"),
            ("example-sermon-twenty", "September 21, 2025"),
        ],
    )
    site.list_series("romans", [("example-sermon-fifty", "March 10, 2024")])
    return site
