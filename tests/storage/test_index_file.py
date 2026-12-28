import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.storage.index_file import (
    COLUMNS,
    IndexRow,
    IndexUnreadable,
    build_row,
    merge_rows,
    read_index,
    write_index,
)
from tests.factories import make_sermon
from tests.fakes import START


def row(**overrides: str) -> IndexRow:
    values = dict.fromkeys(COLUMNS, "")
    values.update(sermon_id="1", date="2025-09-28", position="1", audio_status="ok")
    values.update(overrides)
    return IndexRow(**values)


def test_columns_match_the_spec() -> None:
    assert COLUMNS == (
        "sermon_id",
        "church",
        "date",
        "series",
        "position",
        "series_size",
        "speaker",
        "title",
        "scripture",
        "scripture_raw",
        "books",
        "filename",
        "format",
        "page_url",
        "audio_url",
        "audio_status",
        "indexed_at",
    )


def test_build_row() -> None:
    sermon = make_sermon(passages=("1 Cor. 1:1", "Jn 3:16", "John 4"))
    built = build_row(
        sermon,
        filename="f.mp3",
        audio_format=AudioFormat.MP3,
        audio_url="https://x/a.mp3",
        audio_status="ok",
        indexed_at=START,
    )
    assert built == IndexRow(
        sermon_id="10002",
        church="Grace Fellowship",
        date="2025-09-28",
        series="Example Series One",
        position="7",
        series_size="7",
        speaker="Example Pastor E",
        title="Example Sermon Thirty Six",
        scripture="1 Corinthians 1:1; John 3:16; John 4",
        scripture_raw="1 Cor. 1:1; Jn 3:16; John 4",
        books="1 Corinthians; John",
        filename="f.mp3",
        format="mp3",
        page_url="https://grace.example.org/sermons/example-sermon-thirty-six/",
        audio_url="https://x/a.mp3",
        audio_status="ok",
        indexed_at="2026-10-01T12:00:00+00:00",
    )


def test_build_row_for_a_sermon_without_audio_or_speaker() -> None:
    built = build_row(
        make_sermon(speaker=None, passages=()),
        filename="",
        audio_format=None,
        audio_url=None,
        audio_status="no_audio",
        indexed_at=START,
    )
    assert (built.speaker, built.scripture, built.books, built.audio_url) == ("", "", "", "")


def test_written_file_starts_with_a_bom_and_the_header(tmp_path: Path) -> None:
    path = tmp_path / "index.csv"
    write_index(path, [row()])
    assert path.read_bytes().startswith(b"\xef\xbb\xbfsermon_id,church,date,")


def test_merge_replaces_matched_rows_and_keeps_the_rest() -> None:
    existing = {"1": row(sermon_id="1", title="old"), "2": row(sermon_id="2")}
    merged = merge_rows(existing, [row(sermon_id="1", title="new")])
    assert {r.sermon_id: r.title for r in merged} == {"1": "new", "2": ""}


def test_merge_keeps_an_existing_row_when_the_fresh_one_is_an_error() -> None:
    good = row(sermon_id="1", audio_url="https://x/a.mp3")
    merged = merge_rows({"1": good}, [row(sermon_id="1", audio_status="error")])
    assert merged == [good]


def test_merge_adds_an_error_row_when_there_is_no_existing_row() -> None:
    assert merge_rows({}, [row(audio_status="error")])[0].audio_status == "error"


def test_rows_sort_by_date_then_position_then_id() -> None:
    rows = [
        row(sermon_id="3", date="2025-09-28", position="2"),
        row(sermon_id="9", date="2024-01-01", position="5"),
        row(sermon_id="2", date="2025-09-28", position="10"),
        row(sermon_id="1", date="2025-09-28", position="2"),
    ]
    assert [r.sermon_id for r in merge_rows({}, rows)] == ["9", "1", "3", "2"]


def test_missing_file_reads_as_empty(tmp_path: Path) -> None:
    assert read_index(tmp_path / "index.csv") == {}


@pytest.mark.parametrize(
    "content",
    [
        b"\xef\xbb\xbfsomething,else\r\n1,2\r\n",
        b"\xef\xbb\xbf" + ",".join(COLUMNS).encode() + b"\r\n1,2\r\n",
        b"\xff\xfe\x00not utf-8",
    ],
)
def test_unreadable_files_raise_index_unreadable(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "index.csv"
    path.write_bytes(content)
    with pytest.raises(IndexUnreadable):
        read_index(path)


_cell = st.text(
    alphabet=st.characters(exclude_characters="\x00", exclude_categories=["Cs"]), max_size=20
)
_rows = st.lists(
    st.builds(IndexRow, **{column: _cell for column in COLUMNS}),
    unique_by=lambda r: r.sermon_id,
    max_size=5,
)


# Each example writes a real file, and Windows file creation (antivirus scanning) can
# exceed Hypothesis's 200 ms deadline under a parallel run, so no deadline here.
@settings(deadline=None)
@given(_rows)
def test_any_rows_round_trip(rows: list[IndexRow]) -> None:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "index.csv"
        write_index(path, rows)
        assert read_index(path) == {r.sermon_id: r for r in rows}


def test_merge_sorts_non_ascii_numerals_without_raising() -> None:
    rows = [row(sermon_id="2", position="²"), row(sermon_id="1", position="1")]
    assert [r.sermon_id for r in merge_rows({}, rows)] == ["2", "1"]


def test_duplicate_ids_in_the_existing_file_raise_index_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "index.csv"
    write_index(path, [row(sermon_id="1", title="a"), row(sermon_id="1", title="b")])
    with pytest.raises(IndexUnreadable, match="duplicate"):
        read_index(path)


def test_zero_byte_file_raises_index_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "index.csv"
    path.write_bytes(b"")
    with pytest.raises(IndexUnreadable):
        read_index(path)


def test_row_with_too_many_fields_raises_index_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "index.csv"
    path.write_bytes(b"\xef\xbb\xbf" + ",".join(COLUMNS).encode() + b"\r\n" + b"x," * 20 + b"\r\n")
    with pytest.raises(IndexUnreadable, match="wrong number"):
        read_index(path)


def test_rows_with_text_ids_sort_naturally() -> None:
    rows = [row(sermon_id="b-10"), row(sermon_id="b-2"), row(sermon_id="a")]
    assert [r.sermon_id for r in merge_rows({}, rows)] == ["a", "b-2", "b-10"]


def test_build_row_for_a_sermon_without_a_series() -> None:
    sermon = make_sermon(series=None, position=None, series_size=None)
    built = build_row(
        sermon,
        filename="x.mp3",
        audio_format=None,
        audio_url=None,
        audio_status="no_audio",
        indexed_at=START,
    )
    assert (built.series, built.position, built.series_size) == ("", "", "")


def test_a_row_without_a_position_sorts_after_numbered_rows_that_day() -> None:
    rows = [row(sermon_id="1", position=""), row(sermon_id="2", position="3")]
    assert [r.sermon_id for r in merge_rows({}, rows)] == ["2", "1"]


def test_a_sermon_not_yet_downloaded_has_no_format() -> None:
    built = build_row(
        make_sermon(),
        filename="x.mp3",
        audio_format=None,
        audio_url=None,
        audio_status="no_audio",
        indexed_at=START,
    )
    assert built.format == ""


def test_an_index_written_before_the_format_column_still_reads(tmp_path: Path) -> None:
    legacy = [column for column in COLUMNS if column != "format"]
    values = dict.fromkeys(legacy, "") | {"sermon_id": "1", "date": "2025-09-28"}
    path = tmp_path / "index.csv"
    path.write_text(
        ",".join(legacy) + "\n" + ",".join(values[c] for c in legacy) + "\n",
        encoding="utf-8-sig",
    )
    rows = read_index(path)
    assert rows["1"].format == ""
    assert rows["1"].date == "2025-09-28"
