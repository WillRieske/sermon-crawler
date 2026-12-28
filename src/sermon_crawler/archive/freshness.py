"""Is a series page's newest snapshot still current? (spec section 5, step 6)."""

from __future__ import annotations

from enum import StrEnum


class Freshness(StrEnum):
    """What comparing a series page's live listing with its newest snapshot shows."""

    FRESH = "fresh"  # the same sermons: no new save
    CHANGED = "changed"  # sermons were added or removed: save again
    UNPARSEABLE = "unparseable"  # the snapshot lists nothing: treat it as out of date (E30)


def compare_listings(live: frozenset[str], snapshot: frozenset[str]) -> Freshness:
    """Compare the sermon URLs a series page lists live and in its snapshot.

    ``live`` must not be empty: an empty live listing means the site's markup changed and
    the comparison would be meaningless (E28), so the caller reports it instead.
    """
    if not live:
        msg = "an empty live listing cannot be compared (spec E28)"
        raise ValueError(msg)
    if not snapshot:
        return Freshness.UNPARSEABLE
    return Freshness.FRESH if live == snapshot else Freshness.CHANGED
