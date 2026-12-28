import pytest

from sermon_crawler.archive.freshness import Freshness, compare_listings

A = "https://grace.example.org/sermons/a/"
B = "https://grace.example.org/sermons/b/"


@pytest.mark.parametrize(
    ("live", "snapshot", "expected"),
    [
        ({A, B}, {A, B}, Freshness.FRESH),
        ({A, B}, {A}, Freshness.CHANGED),  # a sermon was added since the snapshot
        ({A}, {A, B}, Freshness.CHANGED),  # a sermon was removed
        ({A}, {B}, Freshness.CHANGED),
        ({A, B}, set(), Freshness.UNPARSEABLE),  # E30
    ],
)
def test_compare_listings(live: set[str], snapshot: set[str], expected: Freshness) -> None:
    assert compare_listings(frozenset(live), frozenset(snapshot)) is expected


def test_an_empty_live_listing_cannot_be_compared() -> None:
    with pytest.raises(ValueError, match="E28"):
        compare_listings(frozenset(), frozenset({A}))
