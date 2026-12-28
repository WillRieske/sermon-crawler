"""Builders for domain objects with Grace Fellowship defaults."""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from sermon_crawler.domain.bible import parse_passage
from sermon_crawler.domain.church import Church
from sermon_crawler.domain.sermon import Series, Sermon, SermonDraft, Speaker

CHURCH = Church(
    slug="grace-fellowship", name="Grace Fellowship", base_url="https://grace.example.org"
)
SERIES_ONE = Series(
    id="501",
    name="Example Series One",
    slug="example-series-one",
    url="https://grace.example.org/sermons/series/example-series-one/",
)
PASTOR_E = Speaker(id="31", name="Example Pastor E", slug="example-pastor-e")
BOB = Speaker(id="7", name="Bob Smith", slug="bob-smith")
HEAD = "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21"
LIGHT_NAME = f"{HEAD} - Example Sermon Thirty Six.mp3"


def make_draft(
    *,
    id: str = "10002",
    slug: str = "example-sermon-thirty-six",
    title: str = "Example Sermon Thirty Six",
    date: dt.date = dt.date(2025, 9, 28),
    published: dt.datetime | Literal["day after"] | None = "day after",
    series: Series | None = SERIES_ONE,
    speaker: Speaker | None = PASTOR_E,
    passages: tuple[str, ...] = ("John 3:16-21",),
    church: Church = CHURCH,
) -> SermonDraft:
    return SermonDraft(
        church=church,
        id=id,
        slug=slug,
        title=title,
        date=date,
        published=(
            dt.datetime.combine(date + dt.timedelta(days=1), dt.time(9, 0))
            if isinstance(published, str)
            else published
        ),
        series=series,
        speaker=speaker,
        passages=tuple(parse_passage(text) for text in passages),
        page_url=f"{church.base_url}/sermons/{slug}/",
    )


def make_sermon(
    *, position: int | None = 7, series_size: int | None = 7, **overrides: Any
) -> Sermon:
    return make_draft(**overrides).placed(position, series_size)


#: The M1 downloads table, which is also the one the M2 ledger (schema version 0) holds.
M1_SCHEMA = """
CREATE TABLE downloads (
    church TEXT NOT NULL,
    sermon_id INTEGER NOT NULL,
    filename TEXT NOT NULL COLLATE NOCASE,
    audio_url TEXT NOT NULL,
    downloaded_at TEXT NOT NULL,
    PRIMARY KEY (church, sermon_id)
);
"""
M2_ARCHIVE_SCHEMA = """
CREATE TABLE archived_urls (
    url TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('archived', 'submitted', 'failed')),
    snapshot_timestamp TEXT,
    checked_at TEXT NOT NULL
);
"""


def version_0_ledger(
    path: Path,
    downloads: Iterable[tuple[str, int, str, str, str]] = (),
    archived: Iterable[tuple[str, str, str | None, str]] = (),
) -> None:
    """Write a ``state.db`` in the M2 layout: integer ids, no format column, archive table.

    Rows are ``(church, sermon_id, filename, audio_url, downloaded_at)`` and
    ``(url, status, snapshot_timestamp, checked_at)``.
    """
    with closing(sqlite3.connect(path)) as db:
        db.executescript(M1_SCHEMA + M2_ARCHIVE_SCHEMA)
        db.executemany("INSERT INTO downloads VALUES (?, ?, ?, ?, ?)", downloads)
        db.executemany("INSERT INTO archived_urls VALUES (?, ?, ?, ?)", archived)
        db.commit()
