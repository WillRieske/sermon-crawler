import datetime as dt
import random

from hypothesis import given
from hypothesis import strategies as st

from sermon_crawler.domain.positions import assign_positions, natural_key
from sermon_crawler.domain.sermon import Series, Sermon, SermonDraft
from tests.factories import SERIES_ONE, make_draft

ROMANS = Series(
    id="503", name="Romans", slug="romans", url="https://grace.example.org/sermons/series/romans/"
)


def test_positions_follow_sermon_date_within_each_series() -> None:
    drafts = [
        make_draft(id="3", date=dt.date(2025, 9, 28)),
        make_draft(id="1", date=dt.date(2025, 9, 14)),
        make_draft(id="9", date=dt.date(2024, 3, 10), series=ROMANS),
        make_draft(id="2", date=dt.date(2025, 9, 21)),
    ]
    placed = {s.id: (s.position, s.series_size) for s in assign_positions(drafts)}
    assert placed == {"1": (1, 3), "2": (2, 3), "3": (3, 3), "9": (1, 1)}


def test_same_date_ties_break_by_publish_time_then_id() -> None:
    day = dt.date(2025, 9, 28)
    drafts = [
        make_draft(id="5", date=day, published=dt.datetime(2025, 9, 29, 9, 0)),
        make_draft(id="4", date=day, published=dt.datetime(2025, 9, 29, 9, 0)),
        make_draft(id="1", date=day, published=dt.datetime(2025, 9, 30, 9, 0)),
    ]
    assert [s.id for s in assign_positions(drafts) if s.series == SERIES_ONE] == ["4", "5", "1"]


def test_result_is_sorted_by_date_then_position() -> None:
    drafts = [
        make_draft(id="1", date=dt.date(2025, 9, 28)),
        make_draft(id="2", date=dt.date(2024, 3, 10), series=ROMANS),
    ]
    assert [s.id for s in assign_positions(drafts)] == ["2", "1"]


_drafts = st.lists(
    st.builds(
        make_draft,
        id=st.integers(1, 10**6).map(str),
        date=st.dates(dt.date(2015, 1, 1), dt.date(2026, 12, 31)),
        series=st.sampled_from([SERIES_ONE, ROMANS]),
    ),
    max_size=30,
    unique_by=lambda d: d.id,
)


@given(_drafts, st.randoms())
def test_positions_number_each_series_without_gaps_in_any_input_order(
    drafts: list[SermonDraft], rng: random.Random
) -> None:
    shuffled = list(drafts)
    rng.shuffle(shuffled)
    first, second = assign_positions(drafts), assign_positions(shuffled)
    assert first == second
    for series in (SERIES_ONE, ROMANS):
        positions = sorted(
            s.position for s in first if s.series == series and s.position is not None
        )
        assert positions == list(range(1, len(positions) + 1))
        assert {s.series_size for s in first if s.series == series} <= {len(positions)}


_with_publish_times = st.lists(
    st.builds(
        make_draft,
        id=st.integers(1, 10**6).map(str),
        date=st.sampled_from([dt.date(2025, 9, 7), dt.date(2025, 9, 14)]),
        published=st.datetimes(dt.datetime(2025, 9, 2), dt.datetime(2025, 10, 1)),
        series=st.sampled_from([SERIES_ONE, ROMANS]),
    ),
    max_size=30,
    unique_by=lambda d: d.id,
)


@given(_with_publish_times)
def test_positions_follow_date_then_published_then_id_within_a_series(
    drafts: list[SermonDraft],
) -> None:
    placed = assign_positions(drafts)
    by_id = {d.id: d for d in drafts}
    for series in (SERIES_ONE, ROMANS):
        in_position_order = sorted((s for s in placed if s.series == series), key=_position)
        keys = [
            (by_id[s.id].date, by_id[s.id].published, natural_key(s.id)) for s in in_position_order
        ]
        assert keys == sorted(keys)


def _position(sermon: Sermon) -> int:
    assert sermon.position is not None
    return sermon.position


def test_ids_with_more_digits_sort_later_on_a_tie() -> None:
    day = dt.date(2025, 9, 28)
    published = dt.datetime(2025, 9, 29, 9, 0)
    drafts = [make_draft(id=i, date=day, published=published) for i in ("10", "9", "100")]
    assert [s.id for s in assign_positions(drafts)] == ["9", "10", "100"]


def test_natural_key_compares_digit_runs_as_numbers() -> None:
    names = ["part-10", "part-2", "intro", "part-2b"]
    assert sorted(names, key=natural_key) == ["intro", "part-2", "part-2b", "part-10"]


@given(st.lists(st.integers(min_value=0, max_value=10**12), unique=True))
def test_natural_order_of_decimal_ids_is_numeric_order(ids: list[int]) -> None:
    """Every Loud id is decimal digits, so string ids keep every M1 position (ext spec 3.1)."""
    assert sorted(map(str, ids), key=natural_key) == [str(i) for i in sorted(ids)]


def test_natural_key_orders_digit_runs_too_long_for_int() -> None:
    huge = "9" * 5000
    names = [f"a{huge}0", f"a{huge}", "a0" + huge, "a10"]
    assert sorted(names, key=natural_key) == ["a10", f"a{huge}", "a0" + huge, f"a{huge}0"]
    assert natural_key(f"a{huge}") == natural_key("a0" + huge)


@given(st.lists(st.integers(min_value=0, max_value=10**12), unique=True), st.integers(0, 3))
def test_leading_zeros_never_change_natural_order(ids: list[int], zeros: int) -> None:
    padded = ["0" * zeros + str(i) for i in ids]
    assert sorted(padded, key=natural_key) == ["0" * zeros + str(i) for i in sorted(ids)]


def test_a_sermon_without_a_series_gets_no_position_and_sorts_after_numbered_ones() -> None:
    day = dt.date(2025, 9, 28)
    loose = make_draft(id="1", date=day, series=None)
    numbered = make_draft(id="2", date=day)
    placed = assign_positions([loose, numbered])
    assert [(s.id, s.position, s.series_size) for s in placed] == [("2", 1, 1), ("1", None, None)]


def test_a_missing_publish_time_sorts_after_a_known_one() -> None:
    day = dt.date(2025, 9, 28)
    drafts = [
        make_draft(id="1", date=day, published=None),
        make_draft(id="2", date=day, published=dt.datetime(2025, 9, 29, 9, 0)),
    ]
    assert [s.id for s in assign_positions(drafts)] == ["2", "1"]


def test_sermons_without_publish_times_order_by_id() -> None:
    day = dt.date(2025, 9, 28)
    drafts = [make_draft(id=i, date=day, published=None) for i in ("b-10", "b-2")]
    assert [s.id for s in assign_positions(drafts)] == ["b-2", "b-10"]


def test_unnumbered_same_day_sermons_order_by_natural_id() -> None:
    day = dt.date(2025, 9, 28)
    drafts = [make_draft(id=i, date=day, series=None) for i in ("10", "9")]
    assert [s.id for s in assign_positions(drafts)] == ["9", "10"]


def test_only_ascii_digits_form_a_numeric_run() -> None:
    arabic_three, arabic_ten = "\u0663", "\u0661\u0660"
    ids = ["a10", "a9", f"a{arabic_three}", f"a{arabic_ten}"]
    # Non-ASCII digits are ordinary text, so they sort after every ASCII digit run's key
    assert sorted(ids, key=natural_key) == ["a9", "a10", f"a{arabic_ten}", f"a{arabic_three}"]
    assert natural_key(f"a{arabic_three}") == (("a\u0663", 0, ""),)
