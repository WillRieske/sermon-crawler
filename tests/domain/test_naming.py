import datetime as dt
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.naming import (
    DELIMITER,
    PART_SUFFIX,
    FilenameTooLong,
    build_filename,
    passages_field,
    sanitize_field,
    utf16_length,
)
from sermon_crawler.domain.sermon import Series, Speaker
from tests.factories import make_sermon

EN_DASH = chr(0x2013)
DIR = 40  # a typical absolute church-folder length


def name_of(**overrides: Any) -> str:
    return build_filename(make_sermon(**overrides), AudioFormat.MP3, directory_length=DIR).name


def test_spec_example() -> None:
    assert name_of() == (
        "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21"
        " - Example Sermon Thirty Six.mp3"
    )


def test_missing_passage_drops_the_field_and_its_delimiter() -> None:
    easter = Series(id="1", name="Easter", slug="easter", url="u")
    name = name_of(
        date=dt.date(2019, 4, 21),
        series=easter,
        position=1,
        speaker=Speaker(id="2", name="Example Pastor F", slug="example-pastor-f"),
        passages=(),
        title="Example Sermon Forty Two",
    )
    assert name == "2019-04-21 - Easter 01 - Example Pastor F - Example Sermon Forty Two.mp3"


def test_missing_speaker_and_passage() -> None:
    assert name_of(speaker=None, passages=()) == (
        "2025-09-28 - Example Series One 07 - Example Sermon Thirty Six.mp3"
    )


def test_multiple_passages_are_comma_joined_with_dots_for_colons() -> None:
    assert passages_field(make_sermon(passages=("John 3:16-21", "Jn 4:1")).passages) == (
        "John 3.16-21, John 4.1"
    )


def test_unparsed_passage_uses_cleaned_text() -> None:
    assert passages_field(make_sermon(passages=("Hezekiah 4 : 2",)).passages) == "Hezekiah 4.2"


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("Example Pt. 2 - 7", "Example Pt. 2 \u2013 7"),
        ('What? "Why" / How*', "What Why How"),
        ("Amen...", "Amen"),
        ("  - Grace -  ", "Grace"),
        ("a - - b", "a \u2013 \u2013 b"),
        ("tab\there", "tab here"),
    ],
)
def test_sanitize_field(raw: str, clean: str) -> None:
    assert sanitize_field(raw) == clean


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("a\ud800b", "ab"),  # a lone surrogate cannot be encoded as UTF-8
        ("a\udcffb", "ab"),
        ("a\x80b\x9fc", "abc"),  # C1 controls
        ("evil\u202egpj.exe", "evilgpj.exe"),  # right-to-left override
        ("a\u2066b\u2069c\u200ed\u200fe", "abcde"),  # isolates and directional marks
        ("a\u200bb\u2060c\ufeffd", "abcd"),  # zero-width space, word joiner, byte-order mark
        ("\u200d\u200cGrace\u200d", "Grace"),  # joiners at a field's edge
        ("\u200b\u200b", ""),  # nothing visible is nothing
        ("\U0001f468\u200d\U0001f469", "\U0001f468\u200d\U0001f469"),  # an emoji joiner stays
    ],
)
def test_sanitize_field_strips_what_spoofs_or_hides(raw: str, clean: str) -> None:
    assert sanitize_field(raw) == clean


@pytest.mark.parametrize("series", ["???", " - ", "\u200b", "..."])
def test_a_series_whose_name_sanitizes_to_nothing_is_left_out_not_numbered_alone(
    series: str,
) -> None:
    name = name_of(series=Series(id="1", name=series, slug="s", url="u"))
    assert " - 07 - " not in name
    assert name.split(DELIMITER)[1] != "07"


def test_long_title_is_truncated_at_a_word_boundary() -> None:
    result = build_filename(
        make_sermon(title="Example Sermon Three With More Words Added"),
        AudioFormat.MP3,
        directory_length=10,
        max_path=112,
    )
    assert result.title_truncated is True
    assert result.name == (
        "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21"
        " - Example Sermon Three.mp3"
    )
    assert 10 + 1 + len(result.name) + len(PART_SUFFIX) <= 112


EMOJI = "\U0001f600"  # one code point, two UTF-16 code units


def _total(name: str) -> int:
    return 10 + 1 + utf16_length(name) + len(PART_SUFFIX)


def test_astral_title_that_fits_in_code_points_is_truncated_to_fit_in_utf16_units() -> None:
    title = EMOJI * 15  # 15 code points but 30 units, over the 21-unit room
    result = build_filename(
        make_sermon(title=title), AudioFormat.MP3, directory_length=10, max_path=112
    )
    assert result.title_truncated is True
    assert result.name.endswith(f" - {EMOJI * 10}.mp3")  # 20 units; an 11th would make 22
    assert _total(result.name) <= 112


def test_a_title_exactly_at_the_budget_is_not_truncated() -> None:
    title = EMOJI * 10 + "b"  # exactly 21 units
    result = build_filename(
        make_sermon(title=title), AudioFormat.MP3, directory_length=10, max_path=112
    )
    assert result.title_truncated is False
    assert result.name.endswith(f" - {title}.mp3")
    assert _total(result.name) == 112


def test_an_astral_character_is_never_split() -> None:
    title = "a" * 20 + EMOJI  # 22 units; the emoji would straddle the 21-unit limit
    result = build_filename(
        make_sermon(title=title), AudioFormat.MP3, directory_length=10, max_path=112
    )
    assert result.name.endswith(" - " + "a" * 20 + ".mp3")
    result.name.encode("utf-16-le")  # a lone surrogate would raise


def test_a_title_with_no_space_in_the_room_is_hard_cut_and_still_fits() -> None:
    result = build_filename(
        make_sermon(title="Supercalifragilisticexpialidocious"),
        AudioFormat.MP3,
        directory_length=10,
        max_path=112,
    )
    assert result.title_truncated is True
    assert result.name.endswith(" - Supercalifragilistice.mp3")  # exactly the 21-unit room
    assert _total(result.name) <= 112


def test_a_title_just_over_the_budget_is_truncated_not_kept() -> None:
    result = build_filename(
        make_sermon(title="a" * 22), AudioFormat.MP3, directory_length=10, max_path=112
    )
    assert result.title_truncated is True
    assert result.name.endswith(" - " + "a" * 21 + ".mp3")
    assert _total(result.name) == 112


def test_an_existing_en_dash_in_a_field_passes_through_unchanged() -> None:
    name = name_of(title=f"Acts 1 {EN_DASH} 8")
    assert name.endswith(f" - Acts 1 {EN_DASH} 8.mp3")


def test_too_long_message_reports_the_true_total_with_the_part_suffix() -> None:
    with pytest.raises(FilenameTooLong, match="88 characters"):
        build_filename(make_sermon(), AudioFormat.MP3, directory_length=10, max_path=60)


def test_a_lone_surrogate_in_a_title_does_not_raise() -> None:
    lone = chr(0xD83D)  # valid in JSON input as "\ud83d"
    result = build_filename(
        make_sermon(title=f"grace {lone} peace"),
        AudioFormat.MP3,
        directory_length=10,
        max_path=112,
    )
    assert result.name.endswith(".mp3")
    assert utf16_length(f"a{lone}b") == 3


def test_title_is_dropped_when_only_the_other_fields_fit() -> None:
    result = build_filename(make_sermon(), AudioFormat.MP3, directory_length=10, max_path=89)
    assert result.title_truncated is True
    assert result.name == "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21.mp3"


def test_raises_when_even_an_empty_title_does_not_fit() -> None:
    with pytest.raises(FilenameTooLong):
        build_filename(make_sermon(), AudioFormat.MP3, directory_length=10, max_path=60)


# BMP only: the "never truncated" property below is sized in code points, and an astral
# character counts double in UTF-16, which would push the worst case over the budget.
_bmp = st.characters(max_codepoint=0xFFFF, exclude_categories=["Cs"])
_text = st.text(alphabet=_bmp, max_size=40)
# Heavy on astral characters, which Windows counts as two path characters.
_astral_text = st.text(
    alphabet=st.sampled_from(["a", " ", "-", "\U0001f600", "\U0001d11e"]), max_size=300
)


# Sized so the name never needs truncation at DIR: a passage's display can be up to 11
# characters longer than its raw text ("Sg 1" -> "Song of Songs 1"). Worst case is
# DIR + 1 + 186 + len(".mp3") + len(".part") = 236 <= 259.
@given(
    series=_text,
    speaker=st.none() | _text,
    passages=st.lists(st.text(alphabet=_bmp, max_size=30), max_size=1),
    title=_text,
)
def test_fields_split_back_exactly(
    series: str, speaker: str | None, passages: list[str], title: str
) -> None:
    sermon = make_sermon(
        series=Series(id="1", name=series, slug="s", url="u"),
        speaker=None if speaker is None else Speaker(id="1", name=speaker, slug="x"),
        passages=tuple(passages),
        title=title,
    )
    result = build_filename(sermon, AudioFormat.MP3, directory_length=DIR)
    assert result.title_truncated is False
    expected = [
        sermon.date.isoformat(),
        f"{sanitize_field(series)} 07" if sanitize_field(series) else "",
        sanitize_field(speaker or ""),
        sanitize_field(passages_field(sermon.passages)),
        sanitize_field(title),
    ]
    stem = result.name.removesuffix(".mp3")
    assert stem.split(DELIMITER) == [field for field in expected if field]
    assert "  " not in result.name
    assert not stem.startswith(DELIMITER.strip())
    assert not stem.endswith((" -", "-", " "))


@given(
    title=st.text(max_size=300) | _astral_text,
    speaker=st.text(max_size=80) | _astral_text,
    directory=st.integers(3, 150),
)
def test_names_are_windows_legal_and_fit_the_path(title: str, speaker: str, directory: int) -> None:
    sermon = make_sermon(title=title, speaker=Speaker(id="1", name=speaker, slug="x"))
    try:
        result = build_filename(sermon, AudioFormat.MP3, directory_length=directory)
    except FilenameTooLong:
        return
    assert not any(c in result.name for c in '<>:"/\\|?*')
    assert all(ord(c) >= 0x20 and c != "\x7f" for c in result.name)
    # The temporary download path, not just the final one, must fit (Task 16).
    assert directory + 1 + utf16_length(result.name) + len(PART_SUFFIX) <= 259


def test_a_sermon_without_a_series_omits_the_series_field() -> None:
    assert name_of(series=None, position=None, series_size=None) == (
        "2025-09-28 - Example Pastor E - John 3.16-21 - Example Sermon Thirty Six.mp3"
    )


@pytest.mark.parametrize("fmt", list(AudioFormat))
def test_the_extension_follows_the_format(fmt: AudioFormat) -> None:
    result = build_filename(make_sermon(), fmt, directory_length=DIR)
    assert result.name == (
        "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21"
        " - Example Sermon Thirty Six" + fmt.extension
    )


@given(
    speaker=st.none() | _text,
    passages=st.lists(st.text(alphabet=_bmp, max_size=30), max_size=1),
    title=_text,
    fmt=st.sampled_from(AudioFormat),
)
def test_without_a_series_fields_split_back_exactly_and_the_extension_matches(
    speaker: str | None, passages: list[str], title: str, fmt: AudioFormat
) -> None:
    sermon = make_sermon(
        series=None,
        position=None,
        series_size=None,
        speaker=None if speaker is None else Speaker(id="1", name=speaker, slug="x"),
        passages=tuple(passages),
        title=title,
    )
    result = build_filename(sermon, fmt, directory_length=DIR)
    assert result.title_truncated is False
    assert result.name.endswith(fmt.extension)
    expected = [
        sermon.date.isoformat(),
        sanitize_field(speaker or ""),
        sanitize_field(passages_field(sermon.passages)),
        sanitize_field(title),
    ]
    stem = result.name.removesuffix(fmt.extension)
    assert stem.split(DELIMITER) == [field for field in expected if field]
