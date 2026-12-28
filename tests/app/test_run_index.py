import dataclasses
import datetime as dt
from pathlib import Path

import httpx
import pytest

from sermon_crawler.app.context import ExitCode
from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.filters import SermonFilter
from sermon_crawler.domain.naming import PART_SUFFIX, utf16_length
from sermon_crawler.sources.protocol import NoAudio
from sermon_crawler.storage.index_file import IndexRow, read_index, write_index
from tests.app.conftest import Harness
from tests.factories import BOB, HEAD, LIGHT_NAME, make_sermon
from tests.fakes import FakeSource, audio_url_for

LIGHT = make_sermon()
SILENT = make_sermon(id="2", slug="silent", title="Silent", speaker=BOB, position=2)
BROKEN = make_sermon(id="3", slug="broken", title="Broken", date=dt.date(2025, 9, 21), position=3)


def index_rows(harness: Harness) -> dict[str, IndexRow]:
    return read_index(harness.church_dir / "index.csv")


async def test_index_mode_writes_every_matched_sermon_and_downloads_nothing(
    harness: Harness,
) -> None:
    source = FakeSource(
        [LIGHT, SILENT, BROKEN],
        audio={SILENT.id: NoAudio("none"), BROKEN.id: httpx.ConnectError("refused")},
    )
    outcome = await harness.run(source, index=True)
    assert outcome.code is ExitCode.ERRORS  # BROKEN's sermon page failed
    rows = index_rows(harness)
    assert {key: row.audio_status for key, row in rows.items()} == {
        "10002": "ok",
        "2": "no_audio",
        "3": "error",
    }
    assert rows["10002"].audio_url == audio_url_for(LIGHT.id)
    assert rows["10002"].filename == LIGHT_NAME
    assert harness.server.requests == []
    assert not list(harness.church_dir.glob("*.mp3"))
    assert f"Index: {harness.church_dir / 'index.csv'}" in outcome.output
    assert "indexed 3" in outcome.output


async def test_the_index_accumulates_across_filtered_runs(harness: Harness) -> None:
    source = FakeSource([LIGHT, SILENT])
    await harness.run(source, index=True, sermon_filter=SermonFilter(speakers=("pastor",)))
    await harness.run(source, index=True, sermon_filter=SermonFilter(speakers=("bob",)))
    assert set(index_rows(harness)) == {"10002", "2"}


async def test_a_second_identical_run_changes_only_indexed_at(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source, index=True)
    first = index_rows(harness)["10002"]
    await harness.run(source, index=True)
    second = index_rows(harness)["10002"]
    assert second.indexed_at != first.indexed_at
    assert dataclasses.replace(second, indexed_at=first.indexed_at) == first


async def test_a_failed_resolve_keeps_the_existing_good_row(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source, index=True)
    source.audio[LIGHT.id] = httpx.ConnectError("refused")
    await harness.run(source, index=True)
    row = index_rows(harness)["10002"]
    assert (row.audio_status, row.audio_url) == ("ok", audio_url_for(LIGHT.id))


async def test_e19_a_truncated_title_warns_and_indexes_the_short_name(harness: Harness) -> None:
    folder = utf16_length(str(harness.church_dir.absolute()))
    # Leaves 10 characters for the title: "Example Se" backs up to the word "Example".
    max_path = folder + 1 + len(HEAD) + 3 + 10 + len(AudioFormat.MP3.extension) + len(PART_SUFFIX)
    outcome = await harness.run(FakeSource([LIGHT]), index=True, max_path=max_path)
    assert outcome.code is ExitCode.OK
    assert harness.kinds("warnings") == ["title_truncated"]
    assert index_rows(harness)["10002"].filename == f"{HEAD} - Example.mp3"


async def test_e20_a_path_too_long_is_an_error_and_indexes_an_empty_filename(
    harness: Harness,
) -> None:
    max_path = utf16_length(str(harness.church_dir.absolute())) + 20
    outcome = await harness.run(FakeSource([LIGHT]), index=True, max_path=max_path)
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["FilenameTooLong"]
    row = index_rows(harness)["10002"]
    assert (row.filename, row.audio_status) == ("", "ok")


async def test_e22_an_unreadable_index_is_left_alone(harness: Harness) -> None:
    harness.church_dir.mkdir(parents=True)
    index = harness.church_dir / "index.csv"
    index.write_text("edited,in,excel\n", encoding="utf-8")
    outcome = await harness.run(FakeSource([LIGHT]), index=True)
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["IndexUnreadable"]
    assert index.read_text(encoding="utf-8") == "edited,in,excel\n"
    [fallback] = harness.church_dir.glob("index.*.csv")
    assert set(read_index(fallback)) == {"10002"}


async def test_e23_a_locked_index_is_written_beside_it(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = write_index

    def locked(path: Path, rows: list[IndexRow]) -> None:
        if path.name == "index.csv":
            raise PermissionError(13, "The process cannot access the file")
        real_write(path, rows)

    monkeypatch.setattr("sermon_crawler.app.indexing.write_index", locked)
    outcome = await harness.run(FakeSource([LIGHT]), index=True)
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["PermissionError"]
    [fallback] = harness.church_dir.glob("index.*.csv")
    assert set(read_index(fallback)) == {"10002"}
    assert f"Index: {fallback}" in outcome.output


async def test_a_read_error_on_the_index_is_left_alone_and_rows_go_to_the_fallback(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness.church_dir.mkdir(parents=True)
    index = harness.church_dir / "index.csv"
    write_index(index, [])
    before = index.read_bytes()

    def locked(path: Path) -> dict[str, IndexRow]:
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr("sermon_crawler.app.indexing.read_index", locked)
    outcome = await harness.run(FakeSource([LIGHT]), index=True)
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["PermissionError"]
    assert index.read_bytes() == before
    [fallback] = harness.church_dir.glob("index.*.csv")
    assert set(read_index(fallback)) == {"10002"}
    assert f"Index: {fallback}" in outcome.output


async def test_when_both_the_index_and_its_fallback_cannot_be_written_the_run_still_ends(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempted: list[str] = []

    def always_locked(path: Path, rows: list[IndexRow]) -> None:
        attempted.append(path.name)
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr("sermon_crawler.app.indexing.write_index", always_locked)
    outcome = await harness.run(FakeSource([LIGHT]), index=True)
    assert outcome.code is ExitCode.ERRORS
    assert len(attempted) == 2
    assert attempted[0] == "index.csv"
    assert attempted[1].startswith("index.") and attempted[1] != "index.csv"
    assert harness.kinds("errors") == ["PermissionError", "PermissionError"]
    assert not list(harness.church_dir.glob("index*.csv"))
    assert "Summary:" in outcome.output
    assert "indexed 0" in outcome.output
    assert "Index:" not in outcome.output


async def test_the_format_column_shows_only_downloaded_files(harness: Harness) -> None:
    downloaded = make_sermon()
    pending = make_sermon(
        id="2",
        slug="example-sermon-pending",
        title="Example Sermon Pending",
        date=dt.date(2025, 9, 21),
        position=6,
    )
    source = FakeSource([pending, downloaded])
    first = await harness.run(source, sermon_filter=SermonFilter(date_from=downloaded.date))
    assert first.counts()["downloaded"] == 1, first.output
    await harness.run(source, index=True)
    formats = {sermon_id: row.format for sermon_id, row in index_rows(harness).items()}
    assert formats == {downloaded.id: "mp3", pending.id: ""}
