"""A sermon's place in its series (spec section 3.1; extension spec section 3.1)."""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from collections.abc import Iterable

from sermon_crawler.domain.sermon import Sermon, SermonDraft

_DIGIT_RUNS = re.compile(r"([0-9]+)")

NaturalKey = tuple[tuple[str, int, str], ...]


def natural_key(text: str) -> NaturalKey:
    """Sort key comparing runs of ASCII digits as numbers: ``"9" < "10"``, ``"a-2" < "a-10"``.

    Splitting on a captured pattern alternates text and digit runs, so a given index always
    holds the same kind of part and the parts compare like with like. A digit run compares by
    its length without leading zeros, then by those digits: numeric order with no ``int()``,
    which refuses runs longer than 4300 digits. Strings that differ only in leading zeros
    (``"07"``, ``"7"``) get equal keys; callers add the raw text as a last tie-break.

    The key is linear in the id's length, but an id that alternates letters and digits costs
    a tuple per character (about 1 s and 70 MB for a million characters). Ids come from the
    site, so an adapter must reject or cap absurd ones at its boundary (M4/M5 adapters); this
    function trusts its input.
    """
    parts = _DIGIT_RUNS.split(text)
    return tuple(_part_key(part) if i % 2 == 0 else _run_key(part) for i, part in enumerate(parts))


def _part_key(text: str) -> tuple[str, int, str]:
    return (text, 0, "")


def _run_key(digits: str) -> tuple[str, int, str]:
    significant = digits.lstrip("0")
    return ("", len(significant), significant)


def sermon_sort_key(sermon: Sermon) -> tuple[dt.date, bool, int, NaturalKey, str]:
    """Order sermons by date, then position (none last), then id."""
    position = sermon.position
    return (sermon.date, position is None, position or 0, natural_key(sermon.id), sermon.id)


def _series_order(draft: SermonDraft) -> tuple[dt.date, bool, dt.datetime, NaturalKey, str]:
    """Date, then publish time (none last), then id.

    ``datetime.min`` stands in for a missing time. It is only ever compared with another
    missing one, because the flag before it already differs from every known time.
    """
    published = draft.published
    return (
        draft.date,
        published is None,
        published or dt.datetime.min,
        natural_key(draft.id),
        draft.id,
    )


def assign_positions(drafts: Iterable[SermonDraft]) -> list[Sermon]:
    """Number each series' sermons from 1 by (sermon date, publish time, id).

    A sermon with no series gets no number. Positions are computed over whatever drafts are
    passed in, which callers must make the whole catalog, never a filtered subset, so a
    number never depends on filters.
    """
    by_series: dict[str, list[SermonDraft]] = defaultdict(list)
    placed: list[Sermon] = []
    for draft in drafts:
        if draft.series is None:
            placed.append(draft.placed(None, None))
        else:
            by_series[draft.series.id].append(draft)
    for group in by_series.values():
        ordered = sorted(group, key=_series_order)
        placed.extend(d.placed(i, len(ordered)) for i, d in enumerate(ordered, start=1))
    return sorted(placed, key=sermon_sort_key)
