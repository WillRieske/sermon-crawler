"""WordPress REST API shapes for the Loud plugin, validated at the boundary."""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field

SERMON_FIELDS = ",".join(
    (
        "id",
        "slug",
        "link",
        "date",
        "title",
        "loud_sermon_series",
        "loud_sermon_speaker",
        "loud_sermon_passage",
    )
)
TERM_FIELDS = "id,name,slug,link"


class Rendered(BaseModel):
    """A WordPress ``{"rendered": ...}`` field; the text is HTML-escaped."""

    rendered: str


class ApiSermon(BaseModel):
    """A ``loud_sermon`` post. ``date`` is the publish time, not the preached date."""

    id: int
    slug: str
    link: str
    date: dt.datetime
    title: Rendered
    loud_sermon_series: list[int] = Field(default_factory=list)
    loud_sermon_speaker: list[int] = Field(default_factory=list)
    loud_sermon_passage: list[int] = Field(default_factory=list)


class ApiTerm(BaseModel):
    """A series, speaker, or passage taxonomy term."""

    id: int
    name: str
    slug: str
    link: str
