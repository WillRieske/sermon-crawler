"""The CSV table of contents (spec section 5.1)."""

from __future__ import annotations

import csv
import datetime as dt
from collections.abc import Iterable
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import TextIO

from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.positions import natural_key
from sermon_crawler.domain.sermon import Sermon
from sermon_crawler.storage.atomic import write_atomic

# The BOM makes Excel read the file as UTF-8, so en dashes and accents display correctly.
INDEX_ENCODING = "utf-8-sig"


@dataclass(frozen=True)
class IndexRow:
    """One sermon's row. Values are text, exactly as they appear in the CSV."""

    sermon_id: str
    church: str
    date: str
    series: str
    position: str
    series_size: str
    speaker: str
    title: str
    scripture: str
    scripture_raw: str
    books: str
    filename: str
    format: str
    page_url: str
    audio_url: str
    audio_status: str
    indexed_at: str


COLUMNS: tuple[str, ...] = tuple(field.name for field in fields(IndexRow))
#: The columns before M3 added ``format``; such a file still reads (plan Decision 8).
_LEGACY_COLUMNS: tuple[str, ...] = tuple(column for column in COLUMNS if column != "format")


class IndexUnreadable(Exception):
    """The existing index cannot be read back (spec E22)."""


def build_row(
    sermon: Sermon,
    *,
    filename: str,
    audio_format: AudioFormat | None,
    audio_url: str | None,
    audio_status: str,
    indexed_at: dt.datetime,
) -> IndexRow:
    """Describe ``sermon`` as an index row; ``audio_format`` is the downloaded file's."""
    books = dict.fromkeys(p.book.canonical for p in sermon.passages if p.book is not None)
    return IndexRow(
        sermon_id=sermon.id,
        church=sermon.church.name,
        date=sermon.date.isoformat(),
        series=sermon.series.name if sermon.series is not None else "",
        position="" if sermon.position is None else str(sermon.position),
        series_size="" if sermon.series_size is None else str(sermon.series_size),
        speaker=sermon.speaker.name if sermon.speaker is not None else "",
        title=sermon.title,
        scripture="; ".join(passage.display for passage in sermon.passages),
        scripture_raw="; ".join(passage.raw for passage in sermon.passages),
        books="; ".join(books),
        filename=filename,
        format="" if audio_format is None else audio_format.value,
        page_url=sermon.page_url,
        audio_url=audio_url or "",
        audio_status=audio_status,
        indexed_at=indexed_at.isoformat(timespec="seconds"),
    )


def read_index(path: Path) -> dict[str, IndexRow]:
    """Read the index keyed by sermon id; ``{}`` if absent, IndexUnreadable if unusable."""
    if not path.exists():
        return {}
    try:
        with path.open(encoding=INDEX_ENCODING, newline="") as handle:
            reader = csv.DictReader(handle)
            if tuple(reader.fieldnames or ()) not in (COLUMNS, _LEGACY_COLUMNS):
                msg = f"unexpected columns {reader.fieldnames}"
                raise IndexUnreadable(msg)
            rows: dict[str, IndexRow] = {}
            for record in reader:
                if None in record or None in record.values():
                    msg = f"line {reader.line_num} has the wrong number of fields"
                    raise IndexUnreadable(msg)
                parsed = IndexRow(**{"format": "", **record})
                if parsed.sermon_id in rows:
                    msg = f"duplicate sermon_id {parsed.sermon_id!r} for {parsed.church!r}"
                    raise IndexUnreadable(msg)
                rows[parsed.sermon_id] = parsed
            return rows
    except (UnicodeDecodeError, csv.Error) as exc:
        msg = f"{type(exc).__name__}: {exc}"
        raise IndexUnreadable(msg) from exc


def _number(text: str) -> int:
    return int(text) if text.isascii() and text.isdecimal() else 0


def merge_rows(existing: dict[str, IndexRow], fresh: Iterable[IndexRow]) -> list[IndexRow]:
    """Fresh rows win, except that a failed resolve never erases a good existing row."""
    merged = dict(existing)
    for row in fresh:
        if row.audio_status == "error" and row.sermon_id in merged:
            continue
        merged[row.sermon_id] = row
    return sorted(
        merged.values(),
        key=lambda r: (
            r.date,
            r.position == "",
            _number(r.position),
            natural_key(r.sermon_id),
            r.sermon_id,
        ),
    )


def write_index(path: Path, rows: Iterable[IndexRow]) -> None:
    """Write the index atomically."""

    def write(handle: TextIO) -> None:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(asdict(row) for row in rows)

    write_atomic(path, write, encoding=INDEX_ENCODING)
