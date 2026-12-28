from pathlib import Path
from typing import Any

import pytest
from mutagen.id3 import ID3

from sermon_crawler.storage.tagger import TaggingFailed, write_tags
from tests.factories import make_sermon
from tests.fakes import MP3_BYTES


def text(tags: Any, key: str) -> str:
    return str(tags[key].text[0])


def blank(tmp_path: Path) -> Path:
    path = tmp_path / "a.mp3"
    path.write_bytes(MP3_BYTES)
    return path


def test_writes_every_frame_as_id3v23(tmp_path: Path) -> None:
    path = blank(tmp_path)
    write_tags(path, make_sermon(passages=("John 3:16-21", "Jn 4:1")))
    tags = ID3(path)
    assert tags.version == (2, 3, 0)
    assert text(tags, "TIT2") == "Example Sermon Thirty Six"
    assert text(tags, "TPE1") == "Example Pastor E"
    assert text(tags, "TPE2") == "Grace Fellowship"
    assert text(tags, "TPUB") == "Grace Fellowship"
    assert text(tags, "TALB") == "Example Series One"
    assert text(tags, "TRCK") == "7/7"
    # v2.3 stores the date as TYER + TDAT; mutagen merges them back into TDRC on load.
    assert text(tags, "TDRC") == "2025-09-28"
    assert text(tags, "TCON") == "Sermon"
    assert text(tags, "TXXX:Scripture") == "John 3:16-21; Jn 4:1"
    assert tags["WOAS"].url == "https://grace.example.org/sermons/example-sermon-thirty-six/"
    assert path.read_bytes().endswith(MP3_BYTES)


def test_the_raw_frames_on_disk_are_id3v23_date_frames_not_v24(tmp_path: Path) -> None:
    path = blank(tmp_path)
    write_tags(path, make_sermon())
    raw = ID3(path, translate=False)  # no merge of TYER/TDAT back into TDRC
    assert raw.version == (2, 3, 0)
    assert text(raw, "TYER") == "2025"
    assert text(raw, "TDAT") == "2809"  # DDMM
    assert "TDRC" not in raw
    assert raw["TIT2"].encoding == 1  # UTF-16, the only Unicode encoding v2.3 has


def test_absent_speaker_and_passages_omit_their_frames(tmp_path: Path) -> None:
    path = blank(tmp_path)
    write_tags(path, make_sermon(speaker=None, passages=()))
    tags = ID3(path)
    assert "TPE1" not in tags
    assert tags.getall("TXXX:Scripture") == []


def test_retagging_replaces_values_without_duplicating_frames(tmp_path: Path) -> None:
    path = blank(tmp_path)
    write_tags(path, make_sermon())
    write_tags(path, make_sermon(title="Renamed", passages=("Romans 5:1",)))
    tags = ID3(path)
    assert text(tags, "TIT2") == "Renamed"
    assert len(tags.getall("TXXX:Scripture")) == 1
    assert text(tags, "TXXX:Scripture") == "Romans 5:1"


def test_an_unwritable_target_raises_tagging_failed(tmp_path: Path) -> None:
    with pytest.raises(TaggingFailed):
        write_tags(tmp_path, make_sermon())  # a directory, not a file


def test_a_sermon_without_a_series_has_no_album_or_track(tmp_path: Path) -> None:
    path = tmp_path / "a.mp3"
    path.write_bytes(MP3_BYTES)
    write_tags(path, make_sermon())
    write_tags(path, make_sermon(series=None, position=None, series_size=None))
    tags = ID3(path)
    assert "TALB" not in tags  # the earlier album was removed, not left stale
    assert "TRCK" not in tags
    assert str(tags["TIT2"]) == "Example Sermon Thirty Six"
