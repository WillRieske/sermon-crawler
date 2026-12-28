import pytest
from hypothesis import given
from hypothesis import strategies as st

from sermon_crawler.domain.bible import (
    Book,
    Passage,
    book_from_name,
    book_names,
    clean_passage_text,
    parse_passage,
)


@pytest.mark.parametrize(
    ("raw", "book", "reference", "display"),
    [
        ("John 3:16-21", Book.JOHN, "3:16-21", "John 3:16-21"),
        ("1 Corinthians 1:1", Book.FIRST_CORINTHIANS, "1:1", "1 Corinthians 1:1"),
        ("1 Cor. 1:1-2", Book.FIRST_CORINTHIANS, "1:1-2", "1 Corinthians 1:1-2"),
        ("John 1", Book.JOHN, "1", "John 1"),
        ("Luke 12 : 35-48", Book.LUKE, "12:35-48", "Luke 12:35-48"),
        ("Acts 17-34", Book.ACTS, "17-34", "Acts 17-34"),
        ("Esther 3-4", Book.ESTHER, "3-4", "Esther 3-4"),
        ("Ephesians 3:14", Book.EPHESIANS, "3:14", "Ephesians 3:14"),
        ("I Corinthians 13", Book.FIRST_CORINTHIANS, "13", "1 Corinthians 13"),
        ("Psalm 23", Book.PSALMS, "23", "Psalms 23"),
        ("Song of Solomon 2:1\u20137", Book.SONG_OF_SONGS, "2:1-7", "Song of Songs 2:1-7"),
        ("Romans", Book.ROMANS, "", "Romans"),
        ("1 Chronicles 29:1-20", Book.FIRST_CHRONICLES, "29:1-20", "1 Chronicles 29:1-20"),
        ("John3:16", Book.JOHN, "3:16", "John 3:16"),
    ],
)
def test_parses_site_passages(raw: str, book: Book, reference: str, display: str) -> None:
    passage = parse_passage(raw)
    assert passage.book is book
    assert passage.reference == reference
    assert passage.display == display
    assert passage.raw == raw


def test_unknown_book_keeps_the_cleaned_text() -> None:
    passage = parse_passage("Hezekiah  4 : 2")
    assert passage.book is None
    assert passage.reference == "Hezekiah 4:2"
    assert passage.display == "Hezekiah 4:2"
    assert passage.raw == "Hezekiah  4 : 2"


def test_clean_passage_text_normalizes_spacing_and_dashes() -> None:
    assert clean_passage_text("  Luke 12 :  35 \u2013 48 ,50 ") == "Luke 12:35-48, 50"


def test_there_are_sixty_six_books() -> None:
    assert len(Book) == 66


@pytest.mark.parametrize(
    ("text", "book"),
    [
        ("luke", Book.LUKE),
        ("1cor", Book.FIRST_CORINTHIANS),
        ("First Corinthians", Book.FIRST_CORINTHIANS),
        ("III John", Book.THIRD_JOHN),
        ("Rev.", Book.REVELATION),
    ],
)
def test_book_from_name(text: str, book: Book) -> None:
    assert book_from_name(text) is book


def test_book_from_name_rejects_unknown_books() -> None:
    assert book_from_name("Hezekiah") is None


@pytest.mark.parametrize("book", list(Book))
def test_every_name_of_every_book_parses_to_that_book(book: Book) -> None:
    for name in book_names(book):
        for text in (f"{name} 3:16", f"{name}. 3:16", f"{name.lower()} 3:16"):
            passage = parse_passage(text)
            assert passage.book is book, text
            assert passage.reference == "3:16", text


@given(st.text(max_size=60))
def test_parsing_is_idempotent(text: str) -> None:
    first = parse_passage(text)
    second = parse_passage(first.display)
    assert (second.book, second.reference, second.display) == (
        first.book,
        first.reference,
        first.display,
    )


@given(
    st.sampled_from(list(Book)).flatmap(lambda b: st.sampled_from(sorted(book_names(b)))),
    st.from_regex(r"[1-9][0-9]?(:[1-9][0-9]?(-[1-9][0-9]?)?)?", fullmatch=True),
)
def test_any_book_name_with_any_reference_round_trips(name: str, reference: str) -> None:
    passage = parse_passage(f"{name} {reference}")
    assert passage.book is not None
    assert passage.reference == reference
    assert parse_passage(passage.display).book is passage.book


@pytest.mark.parametrize("dash", ["\u2013", "\u2014"])
def test_en_and_em_dashes_read_as_hyphens_and_raw_keeps_the_original(dash: str) -> None:
    raw = f"Habakkuk 1:12{dash}2:1"
    assert parse_passage(raw) == Passage(raw=raw, book=Book.HABAKKUK, reference="1:12-2:1")


@given(
    st.lists(
        st.sampled_from(["Hab ", "1", ":", "12", " ", "\u2013", "\u2014", "-"]), max_size=12
    ).map("".join)
)
def test_cleaning_text_with_en_and_em_dashes_is_idempotent(text: str) -> None:
    once = clean_passage_text(text)
    assert clean_passage_text(once) == once
    assert "\u2013" not in once
    assert "\u2014" not in once
