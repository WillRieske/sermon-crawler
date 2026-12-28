import datetime as dt

import pytest
from hypothesis import given
from hypothesis import strategies as st

from sermon_crawler.domain.bible import Book
from sermon_crawler.domain.filters import (
    SermonFilter,
    UnmatchedTerms,
    series_names,
    speaker_names,
    unmatched_terms,
)
from sermon_crawler.domain.sermon import Series, Sermon, Speaker
from tests.factories import PASTOR_E, make_sermon

GENESIS = Series(id="1", name="Genesis", slug="genesis", url="u1")
GENESIS_2 = Series(id="2", name="Genesis Part 2", slug="genesis-part-2", url="u2")
LUKE = Series(id="3", name="The Gospel of Luke", slug="the-gospel-of-luke", url="u3")
BOB = Speaker(id="7", name="Bob Smith", slug="bob-smith")

CATALOG = [
    make_sermon(id="1", series=GENESIS, speaker=BOB, date=dt.date(2020, 1, 5), passages=("Gen 1",)),
    make_sermon(
        id="2", series=GENESIS_2, speaker=PASTOR_E, date=dt.date(2021, 2, 7), passages=("Gen 12",)
    ),
    make_sermon(
        id="3", series=LUKE, speaker=BOB, date=dt.date(2022, 3, 6), passages=("Acts 1", "Luke 2")
    ),
    make_sermon(id="4", series=LUKE, speaker=None, date=dt.date(2022, 3, 13), passages=()),
]


def ids(sermon_filter: SermonFilter) -> list[str]:
    return [s.id for s in CATALOG if sermon_filter.matches(s)]


def test_empty_filter_matches_everything() -> None:
    assert ids(SermonFilter()) == ["1", "2", "3", "4"]


def test_date_bounds_are_inclusive() -> None:
    bounded = SermonFilter(date_from=dt.date(2021, 2, 7), date_to=dt.date(2022, 3, 6))
    assert ids(bounded) == ["2", "3"]


def test_date_from_alone_is_inclusive_and_open_ended() -> None:
    assert ids(SermonFilter(date_from=dt.date(2021, 2, 7))) == ["2", "3", "4"]
    assert ids(SermonFilter(date_from=dt.date(2021, 2, 8))) == ["3", "4"]


def test_date_to_alone_is_inclusive_and_open_ended() -> None:
    assert ids(SermonFilter(date_to=dt.date(2021, 2, 7))) == ["1", "2"]
    assert ids(SermonFilter(date_to=dt.date(2021, 2, 6))) == ["1"]


def test_speaker_is_a_case_insensitive_substring_of_name_or_slug() -> None:
    assert ids(SermonFilter(speakers=("bob",))) == ["1", "3"]
    assert ids(SermonFilter(speakers=("pastor-e",))) == ["2"]


def test_sermon_without_speaker_never_matches_a_speaker_filter() -> None:
    assert ids(SermonFilter(speakers=("o",))) == ["1", "2", "3"]


def test_series_substring_matches_every_series_containing_it() -> None:
    assert ids(SermonFilter(series=("genesis",))) == ["1", "2"]


def test_book_matches_any_passage_regardless_of_series() -> None:
    assert ids(SermonFilter(books=frozenset({Book.LUKE}))) == ["3"]


def test_flags_combine_with_and_repeats_with_or() -> None:
    assert ids(SermonFilter(speakers=("bob",), series=("genesis",))) == ["1"]
    assert ids(SermonFilter(speakers=("bob", "pastor"))) == ["1", "2", "3"]


def test_unmatched_terms_reports_typos() -> None:
    result = unmatched_terms(SermonFilter(speakers=("bob", "bbo"), series=("genisis",)), CATALOG)
    assert result.speakers == ("bbo",)
    assert result.series == ("genisis",)
    assert bool(result) is True
    assert not unmatched_terms(SermonFilter(speakers=("bob",)), CATALOG)


def test_a_term_matching_only_a_series_slug_is_not_reported_unmatched() -> None:
    sluggy = Series(id="9", name="Kings", slug="first-kings-study", url="u9")
    catalog = [*CATALOG, make_sermon(id="9", series=sluggy)]
    assert "study" not in sluggy.name.casefold()
    assert not unmatched_terms(SermonFilter(series=("study",)), catalog)
    assert ids_in(SermonFilter(series=("study",)), catalog) == ["9"]


def ids_in(sermon_filter: SermonFilter, catalog: list[Sermon]) -> list[str]:
    return [s.id for s in catalog if sermon_filter.matches(s)]


@pytest.mark.parametrize(
    ("speakers", "series"),
    [
        (("",), ()),
        ((), ("   ",)),
        ((" bob",), ()),
        ((), ("genesis\t",)),
        (("bob", ""), ()),
    ],
)
def test_a_blank_or_untrimmed_term_is_rejected(
    speakers: tuple[str, ...], series: tuple[str, ...]
) -> None:
    # "" is a substring of every name, so a blank term would silently select everything.
    with pytest.raises(ValueError, match="blank or has surrounding whitespace"):
        SermonFilter(speakers=speakers, series=series)


def test_name_listings_are_sorted_and_unique() -> None:
    assert speaker_names(CATALOG) == ["Bob Smith", "Example Pastor E"]
    assert series_names(CATALOG) == ["Genesis", "Genesis Part 2", "The Gospel of Luke"]


_terms = st.lists(st.sampled_from(["bob", "pastor", "gen", "luke", "zzz"]), max_size=2)
_books = st.frozensets(st.sampled_from([Book.GENESIS, Book.LUKE, Book.ACTS]), max_size=2)


@given(speakers=_terms, series=_terms, books=_books)
def test_flags_and_together(speakers: list[str], series: list[str], books: frozenset[Book]) -> None:
    combined = SermonFilter(speakers=tuple(speakers), series=tuple(series), books=books)
    parts = [
        SermonFilter(speakers=tuple(speakers)),
        SermonFilter(series=tuple(series)),
        SermonFilter(books=books),
    ]
    for sermon in CATALOG:
        assert combined.matches(sermon) == all(p.matches(sermon) for p in parts)


@given(st.sampled_from(["bob", "pastor", "zzz"]), st.sampled_from(["bob", "pastor", "zzz"]))
def test_repeats_or_together(first: str, second: str) -> None:
    both = SermonFilter(speakers=(first, second))
    for sermon in CATALOG:
        assert both.matches(sermon) == (
            SermonFilter(speakers=(first,)).matches(sermon)
            or SermonFilter(speakers=(second,)).matches(sermon)
        )


LOOSE = make_sermon(id="99", series=None, position=None, series_size=None)


def test_a_series_filter_never_matches_a_sermon_without_a_series() -> None:
    assert not SermonFilter(series=("example",)).matches(LOOSE)


def test_a_sermon_without_a_series_passes_when_no_series_is_asked_for() -> None:
    assert SermonFilter().matches(LOOSE)


def test_sermons_without_a_series_add_no_series_name() -> None:
    catalog = [LOOSE, make_sermon()]
    assert series_names(catalog) == ["Example Series One"]
    assert unmatched_terms(SermonFilter(series=("example",)), catalog) == UnmatchedTerms((), ())
