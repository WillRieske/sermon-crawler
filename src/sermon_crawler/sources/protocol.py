"""What a run needs from a church's website, and what an adapter provides (spec 4.1)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from sermon_crawler.clock import Clock
from sermon_crawler.domain.church import Church
from sermon_crawler.domain.sermon import Series, Sermon
from sermon_crawler.issues import IssueLog


class NoAudio(Exception):
    """The sermon page has no audio source: a normal skip, not a failure (spec E14)."""


class CatalogUnavailable(Exception):
    """The site's API failed, so no catalog could be built (spec E7, E8)."""


class AdapterNotBuilt(Exception):
    """A church's adapter is registered so its config loads, but cannot fetch yet (E55)."""


@dataclass(frozen=True)
class CatalogBuild:
    """A freshly built catalog; ``complete`` is False if any sermon had to be excluded."""

    sermons: tuple[Sermon, ...]
    complete: bool


class SermonSource(Protocol):
    """Reads one church's sermons."""

    @property
    def church(self) -> Church:
        """The church this source reads."""
        ...

    async def build_catalog(self, log: IssueLog) -> CatalogBuild:
        """Build the whole catalog; raise CatalogUnavailable if the API itself fails."""
        ...

    async def resolve_audio_url(self, sermon: Sermon) -> str:
        """Return the sermon's mp3 URL; raise NoAudio if its page has none."""
        ...

    async def series_listing(self, series: Series) -> frozenset[str]:
        """The sermon page URLs the live series page lists; raises httpx.HTTPError."""
        ...

    def parse_series_listing(self, html: str) -> frozenset[str]:
        """The sermon page URLs a series page's HTML lists (used on Wayback snapshots)."""
        ...


@dataclass(frozen=True)
class Homepage:
    """A church's homepage as fetched; ``url`` is the final address after redirects."""

    url: str
    html: str

    @property
    def origin(self) -> str:
        """Scheme, host and any port of the final address, e.g. ``https://grace.example.org``.

        Never the user name or password a redirect may carry.
        """
        parts = urlsplit(self.url)
        host = parts.hostname or ""
        if ":" in host:  # an IPv6 address
            host = f"[{host}]"
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{host}{port}"


@dataclass(frozen=True)
class Detection:
    """A detector's proposal: the adapter to use, the church's base URL, and its options."""

    adapter: str
    url: str
    options: BaseModel


@dataclass(frozen=True)
class NotDetected:
    """Why a detector did not recognize a site; ``sermons add`` lists these (E40)."""

    adapter: str
    reason: str


Detector = Callable[[Homepage, httpx.AsyncClient, Clock], Awaitable[Detection | NotDetected]]
SourceFactory = Callable[[Church, BaseModel, httpx.AsyncClient, Clock], SermonSource]


@dataclass(frozen=True)
class Adapter:
    """One platform's code (extension spec section 4.2).

    ``name`` is the value of ``adapter`` in ``churches.toml``; ``options_model`` validates a
    church's ``[churches.<slug>.options]`` table and must forbid unknown keys.
    """

    name: str
    options_model: type[BaseModel]
    detect: Detector
    make_source: SourceFactory
