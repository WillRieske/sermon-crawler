"""Selecting sermons (spec section 3.3)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass

from sermon_crawler.domain.bible import Book
from sermon_crawler.domain.sermon import Sermon


def _contains(term: str, *values: str) -> bool:
    needle = term.casefold()
    return any(needle in value.casefold() for value in values)


@dataclass(frozen=True)
class SermonFilter:
    """Criteria combine with AND; repeated values of one criterion combine with OR."""

    date_from: dt.date | None = None
    date_to: dt.date | None = None
    speakers: tuple[str, ...] = ()
    series: tuple[str, ...] = ()
    books: frozenset[Book] = frozenset()

    def __post_init__(self) -> None:
        """Reject a blank term, which would match every name, and an untrimmed one."""
        for term in (*self.speakers, *self.series):
            if not term or term != term.strip():
                msg = f"filter term {term!r} is blank or has surrounding whitespace"
                raise ValueError(msg)

    def matches(self, sermon: Sermon) -> bool:
        """Return whether ``sermon`` meets every criterion."""
        if self.date_from is not None and sermon.date < self.date_from:
            return False
        if self.date_to is not None and sermon.date > self.date_to:
            return False
        if self.speakers:
            speaker = sermon.speaker
            if speaker is None or not any(
                _contains(term, speaker.name, speaker.slug) for term in self.speakers
            ):
                return False
        if self.series:
            series = sermon.series
            if series is None or not any(
                _contains(term, series.name, series.slug) for term in self.series
            ):
                return False
        return not self.books or any(p.book in self.books for p in sermon.passages)


@dataclass(frozen=True)
class UnmatchedTerms:
    """Filter values that match no speaker or series in the catalog (spec section 6, E2)."""

    speakers: tuple[str, ...]
    series: tuple[str, ...]

    def __bool__(self) -> bool:
        """True when any term matched nothing."""
        return bool(self.speakers or self.series)


def unmatched_terms(sermon_filter: SermonFilter, sermons: Iterable[Sermon]) -> UnmatchedTerms:
    """Find ``--speaker``/``--series`` values that match nothing, likely typos."""
    catalog = list(sermons)
    speakers = {(s.speaker.name, s.speaker.slug) for s in catalog if s.speaker is not None}
    series = {(s.series.name, s.series.slug) for s in catalog if s.series is not None}
    return UnmatchedTerms(
        speakers=tuple(
            t for t in sermon_filter.speakers if not any(_contains(t, *p) for p in speakers)
        ),
        series=tuple(t for t in sermon_filter.series if not any(_contains(t, *p) for p in series)),
    )


def speaker_names(sermons: Iterable[Sermon]) -> list[str]:
    """Every speaker's name, sorted case-insensitively."""
    return sorted({s.speaker.name for s in sermons if s.speaker is not None}, key=str.casefold)


def series_names(sermons: Iterable[Sermon]) -> list[str]:
    """Every series name, sorted case-insensitively."""
    return sorted({s.series.name for s in sermons if s.series is not None}, key=str.casefold)
