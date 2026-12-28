"""Sermons, series, and speakers (spec section 3)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import NamedTuple

from sermon_crawler.domain.bible import Passage
from sermon_crawler.domain.church import Church


class SermonKey(NamedTuple):
    """Identifies a sermon across churches; site ids are only unique within one site."""

    church: str
    sermon_id: str


@dataclass(frozen=True)
class Series:
    """A named group of sermons."""

    id: str
    name: str
    slug: str
    url: str


@dataclass(frozen=True)
class Speaker:
    """The person preaching."""

    id: str
    name: str
    slug: str


@dataclass(frozen=True)
class SermonDraft:
    """Everything known about a sermon before its position in the series is assigned."""

    church: Church
    id: str
    slug: str
    title: str
    date: dt.date
    published: dt.datetime | None
    series: Series | None
    speaker: Speaker | None
    passages: tuple[Passage, ...]
    page_url: str

    def placed(self, position: int | None, series_size: int | None) -> Sermon:
        """Return the finished sermon at ``position`` of ``series_size``."""
        return Sermon(
            church=self.church,
            id=self.id,
            slug=self.slug,
            title=self.title,
            date=self.date,
            published=self.published,
            series=self.series,
            speaker=self.speaker,
            passages=self.passages,
            page_url=self.page_url,
            position=position,
            series_size=series_size,
        )


@dataclass(frozen=True)
class Sermon(SermonDraft):
    """A sermon with its 1-based position in its series (spec section 3.1).

    A sermon with no series has no position and no series size; one with a series has both.
    """

    position: int | None
    series_size: int | None

    def __post_init__(self) -> None:
        """Reject a position or size that does not match whether there is a series."""
        has_series = self.series is not None
        if (self.position is not None, self.series_size is not None) != (has_series, has_series):
            msg = f"sermon {self.id}: a series needs a position and size; only a series has them"
            raise ValueError(msg)

    @property
    def key(self) -> SermonKey:
        """The sermon's identity across churches."""
        return SermonKey(self.church.slug, self.id)
