"""The cached catalog at ``.state/catalog/<church>.json`` (spec section 5, step 1)."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sermon_crawler.config import CATALOG_MAX_AGE
from sermon_crawler.domain.bible import parse_passage
from sermon_crawler.domain.church import Church
from sermon_crawler.domain.sermon import Series, Sermon, Speaker
from sermon_crawler.storage.atomic import write_atomic

SCHEMA_VERSION = 2  # 2 (M3): text ids; series, publish time and position may be null


class CacheInvalid(Exception):
    """The cache file exists but cannot be used (spec E6)."""


@dataclass(frozen=True)
class CachedCatalog:
    """A catalog read back from disk."""

    sermons: tuple[Sermon, ...]
    built_at: dt.datetime
    complete: bool


def _encode(sermon: Sermon) -> dict[str, Any]:
    speaker = sermon.speaker
    series = sermon.series
    return {
        "id": sermon.id,
        "slug": sermon.slug,
        "title": sermon.title,
        "date": sermon.date.isoformat(),
        "published": None if sermon.published is None else sermon.published.isoformat(),
        "series": None
        if series is None
        else {"id": series.id, "name": series.name, "slug": series.slug, "url": series.url},
        "speaker": None
        if speaker is None
        else {"id": speaker.id, "name": speaker.name, "slug": speaker.slug},
        # Passages are stored raw and re-parsed on load: one source of truth for parsing.
        "passages": [passage.raw for passage in sermon.passages],
        "page_url": sermon.page_url,
        "position": sermon.position,
        "series_size": sermon.series_size,
    }


def _text(value: Any) -> str:
    """``value`` when it is a JSON string; TypeError otherwise (an id is never coerced)."""
    if not isinstance(value, str):
        msg = f"expected text, found {value!r}"
        raise TypeError(msg)
    return value


def _optional_int(value: Any) -> int | None:
    return None if value is None else int(value)


def _decode(item: dict[str, Any], church: Church) -> Sermon:
    series = item["series"]
    speaker = item["speaker"]
    published = item["published"]
    return Sermon(
        church=church,
        id=_text(item["id"]),
        slug=str(item["slug"]),
        title=str(item["title"]),
        date=dt.date.fromisoformat(item["date"]),
        published=None if published is None else dt.datetime.fromisoformat(published),
        series=None
        if series is None
        else Series(
            id=_text(series["id"]),
            name=str(series["name"]),
            slug=str(series["slug"]),
            url=str(series["url"]),
        ),
        speaker=None
        if speaker is None
        else Speaker(id=_text(speaker["id"]), name=str(speaker["name"]), slug=str(speaker["slug"])),
        passages=tuple(parse_passage(str(raw)) for raw in item["passages"]),
        page_url=str(item["page_url"]),
        position=_optional_int(item["position"]),
        series_size=_optional_int(item["series_size"]),
    )


def save_catalog(
    path: Path,
    church: Church,
    sermons: Iterable[Sermon],
    *,
    built_at: dt.datetime,
    complete: bool,
) -> None:
    """Write the catalog atomically."""
    document = {
        "schema_version": SCHEMA_VERSION,
        "church": church.slug,
        "built_at": built_at.isoformat(),
        "complete": complete,
        "sermons": [_encode(sermon) for sermon in sermons],
    }
    write_atomic(path, lambda handle: json.dump(document, handle, ensure_ascii=False, indent=1))


def load_catalog(path: Path, church: Church) -> CachedCatalog | None:
    """Read the cache; None if absent, CacheInvalid if unusable."""
    if not path.exists():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        version = document.get("schema_version")
        if isinstance(version, bool) or version != SCHEMA_VERSION:
            msg = f"schema version {version!r}, expected {SCHEMA_VERSION}"
            raise CacheInvalid(msg)
        if document["church"] != church.slug:
            msg = f"cache is for church {document['church']!r}, not {church.slug!r}"
            raise CacheInvalid(msg)
        built_at = dt.datetime.fromisoformat(document["built_at"])
        if built_at.tzinfo is None:
            msg = "built_at has no timezone"
            raise CacheInvalid(msg)
        complete = document["complete"]
        if not isinstance(complete, bool):
            msg = "complete is not a boolean"
            raise CacheInvalid(msg)
        sermons = tuple(_decode(item, church) for item in document["sermons"])
    except CacheInvalid:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        msg = f"{type(exc).__name__}: {exc}"
        raise CacheInvalid(msg) from exc
    return CachedCatalog(sermons=sermons, built_at=built_at, complete=complete)


def is_usable(
    cached: CachedCatalog,
    *,
    now: dt.datetime,
    refresh: bool,
    max_age: dt.timedelta = CATALOG_MAX_AGE,
) -> bool:
    """A cache is reused only if fresh, complete, and no refresh was asked for."""
    age = now - cached.built_at
    return not refresh and cached.complete and dt.timedelta(0) <= age < max_age
