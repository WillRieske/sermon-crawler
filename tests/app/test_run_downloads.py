import asyncio
import datetime as dt
import errno
import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from mutagen.id3 import ID3

from sermon_crawler.app.context import ExitCode
from sermon_crawler.app.run_log import RunLog
from sermon_crawler.config import DOWNLOAD_CONCURRENCY
from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.naming import PART_SUFFIX, utf16_length
from sermon_crawler.domain.sermon import Series, Sermon, SermonKey
from sermon_crawler.storage.downloader import DiskFull
from sermon_crawler.storage.ledger import Ledger
from sermon_crawler.storage.tagger import TaggingFailed
from tests.app.conftest import Harness
from tests.factories import BOB, HEAD, LIGHT_NAME, make_sermon
from tests.fakes import MP3_BYTES, START, FakeSource, audio_url_for

LIGHT = make_sermon()
OTHER = make_sermon(
    id="2", slug="other", title="Other", speaker=BOB, date=dt.date(2025, 9, 21), position=6
)


def title_of(path: Path) -> str:
    tags: Any = ID3(path)
    return str(tags["TIT2"].text[0])


def numbered(count: int) -> list[Sermon]:
    return [
        make_sermon(id=str(n), slug=f"s{n}", title=f"T{n}", position=n) for n in range(1, count + 1)
    ]


async def test_downloads_tags_and_records_new_sermons(harness: Harness) -> None:
    outcome = await harness.run(FakeSource([LIGHT, OTHER]))
    assert outcome.code is ExitCode.OK
    assert title_of(harness.church_dir / LIGHT_NAME) == "Example Sermon Thirty Six"
    assert (harness.church_dir / LIGHT_NAME).read_bytes().endswith(MP3_BYTES)
    assert sorted(harness.server.requests) == sorted([audio_url_for("2"), audio_url_for("10002")])
    assert "downloaded 2" in outcome.output
    assert not list(harness.church_dir.glob("*.part"))


async def test_keeps_exactly_the_download_cap_in_flight(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    sermons = numbered(DOWNLOAD_CONCURRENCY + 2)
    in_flight = 0
    peak = 0

    async def slow(client: httpx.AsyncClient, url: str, part: Path, *, clock: object) -> int:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            # Wait for every download to overlap; only the cap can stop that. The timeout
            # keeps a too-tight cap from deadlocking, so it fails the assertion instead.
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 0.1
            while in_flight < len(sermons) and loop.time() < deadline:
                await asyncio.sleep(0.005)
            part.write_bytes(MP3_BYTES)
            return len(MP3_BYTES)
        finally:
            in_flight -= 1

    monkeypatch.setattr("sermon_crawler.app.downloads.download", slow)
    outcome = await harness.run(FakeSource(sermons))
    assert outcome.code is ExitCode.OK
    assert f"downloaded {len(sermons)}" in outcome.output
    # Equality catches both a missing or per-call semaphore (5) and a too-tight one (1).
    assert peak == DOWNLOAD_CONCURRENCY


async def test_a_second_identical_run_downloads_nothing(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source)
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.OK
    assert "skipped 1" in outcome.output
    assert len(harness.server.requests) == 1


async def test_a_title_change_renames_and_retags_without_downloading(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source)
    source.sermons = [make_sermon(title="Example Sermon Renamed")]
    outcome = await harness.run(source, refresh=True)
    assert outcome.code is ExitCode.OK
    assert not (harness.church_dir / LIGHT_NAME).exists()
    assert title_of(harness.church_dir / f"{HEAD} - Example Sermon Renamed.mp3") == (
        "Example Sermon Renamed"
    )
    assert len(harness.server.requests) == 1
    assert "renamed 1" in outcome.output


async def test_an_untracked_file_is_adopted_and_tagged(harness: Harness) -> None:
    harness.church_dir.mkdir(parents=True)
    (harness.church_dir / LIGHT_NAME).write_bytes(MP3_BYTES)
    outcome = await harness.run(FakeSource([LIGHT]))
    assert "adopted 1" in outcome.output
    assert harness.server.requests == []
    assert title_of(harness.church_dir / LIGHT_NAME) == "Example Sermon Thirty Six"


async def test_e16_a_rejected_download_leaves_no_file_and_is_retried_next_run(
    harness: Harness,
) -> None:
    url = audio_url_for(LIGHT.id)
    harness.server.overrides[url] = lambda: httpx.Response(
        200, headers={"Content-Type": "text/html"}, content=b"<html>"
    )
    source = FakeSource([LIGHT])
    first = await harness.run(source)
    assert first.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["DownloadRejected"]
    assert not list(harness.church_dir.iterdir())
    del harness.server.overrides[url]
    second = await harness.run(source)
    assert second.code is ExitCode.OK
    assert (harness.church_dir / LIGHT_NAME).exists()


async def test_e17_a_tagging_failure_leaves_no_file(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(path: Path, sermon: object) -> None:
        raise TaggingFailed("PermissionError: the file is in use by another process")

    monkeypatch.setattr("sermon_crawler.app.downloads.write_tags", locked)
    outcome = await harness.run(FakeSource([LIGHT]))
    assert outcome.code is ExitCode.ERRORS
    [entry] = harness.entries("errors")
    assert (entry["stage"], entry["kind"]) == ("tag", "TaggingFailed")
    assert not list(harness.church_dir.iterdir())


async def test_e18_two_sermons_with_one_filename_are_both_skipped(harness: Harness) -> None:
    twin_series = Series(id="1", name="Example Series One", slug="one-again", url="u")
    twin = make_sermon(id="99", slug="twin", series=twin_series)
    outcome = await harness.run(FakeSource([LIGHT, twin]))
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["filename_collision", "filename_collision"]
    assert harness.server.requests == []


async def test_e18_a_file_owned_by_another_sermon_is_not_overwritten(harness: Harness) -> None:
    harness.church_dir.mkdir(parents=True)
    (harness.church_dir / LIGHT_NAME).write_bytes(b"theirs")
    with Ledger(harness.state / "state.db") as ledger:
        ledger.record_download(
            SermonKey("grace-fellowship", "999"),
            filename=LIGHT_NAME,
            audio_url="u",
            downloaded_at=START,
            audio_format=AudioFormat.MP3,
        )
    outcome = await harness.run(FakeSource([LIGHT]))
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["filename_collision"]
    assert (harness.church_dir / LIGHT_NAME).read_bytes() == b"theirs"


async def test_e19_a_long_title_is_truncated_with_a_warning(harness: Harness) -> None:
    folder = utf16_length(str(harness.church_dir.absolute()))
    # Leaves 10 characters for the title: "Example Se" backs up to the word "Example".
    max_path = folder + 1 + len(HEAD) + 3 + 10 + len(AudioFormat.MP3.extension) + len(PART_SUFFIX)
    outcome = await harness.run(FakeSource([LIGHT]), max_path=max_path)
    assert outcome.code is ExitCode.OK
    assert harness.kinds("warnings") == ["title_truncated"]
    assert (harness.church_dir / f"{HEAD} - Example.mp3").exists()


async def test_e19_the_part_file_of_a_truncated_name_fits_the_path_limit_too(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts: list[Path] = []

    async def record(client: httpx.AsyncClient, url: str, part: Path, *, clock: object) -> int:
        parts.append(part)
        part.write_bytes(MP3_BYTES)
        return len(MP3_BYTES)

    monkeypatch.setattr("sermon_crawler.app.downloads.download", record)
    folder = utf16_length(str(harness.church_dir.absolute()))
    max_path = folder + 1 + len(HEAD) + 3 + 10 + len(AudioFormat.MP3.extension) + len(PART_SUFFIX)
    await harness.run(FakeSource([LIGHT]), max_path=max_path)
    [part] = parts
    assert part.name.endswith(PART_SUFFIX)
    assert utf16_length(str(part.absolute())) <= max_path


async def test_e20_a_path_too_long_skips_the_sermon(harness: Harness) -> None:
    max_path = utf16_length(str(harness.church_dir.absolute())) + 20
    outcome = await harness.run(FakeSource([LIGHT]), max_path=max_path)
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["FilenameTooLong"]
    assert harness.server.requests == []


async def test_e21_disk_full_stops_downloads_after_one_error(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def full(client: httpx.AsyncClient, url: str, part: Path, *, clock: object) -> int:
        calls.append(url)
        raise DiskFull("No space left on device")

    monkeypatch.setattr("sermon_crawler.app.downloads.download", full)
    outcome = await harness.run(FakeSource(numbered(5)))
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["disk_full"]
    assert 1 <= len(calls) <= DOWNLOAD_CONCURRENCY


async def test_e32_an_unexpected_download_failure_is_logged_and_the_rest_continue(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def denied(client: httpx.AsyncClient, url: str, part: Path, *, clock: object) -> int:
        if url == audio_url_for(LIGHT.id):
            raise PermissionError(13, "Access is denied")
        part.write_bytes(MP3_BYTES)
        return len(MP3_BYTES)

    monkeypatch.setattr("sermon_crawler.app.downloads.download", denied)
    outcome = await harness.run(FakeSource([LIGHT, OTHER]))
    assert outcome.code is ExitCode.ERRORS
    [entry] = harness.entries("errors")
    assert (entry["stage"], entry["kind"]) == ("download", "PermissionError")
    assert entry["url"] == audio_url_for(LIGHT.id)
    assert entry["traceback"].startswith("Traceback")
    assert "downloaded 1" in outcome.output


async def test_e31_ctrl_c_mid_download_leaves_no_partial_file(harness: Harness) -> None:
    started = asyncio.Event()

    async def body() -> AsyncIterator[bytes]:
        yield MP3_BYTES
        started.set()
        await asyncio.Event().wait()
        yield b""

    harness.server.overrides[audio_url_for(LIGHT.id)] = lambda: httpx.Response(
        200, headers={"Content-Type": "audio/mpeg"}, content=body()
    )
    output = io.StringIO()
    task = asyncio.create_task(harness.run(FakeSource([LIGHT]), out=output))
    await asyncio.wait_for(started.wait(), 5)
    assert list(harness.church_dir.glob("*.part"))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert "Interrupted; partial downloads were removed." in output.getvalue()
    assert "Summary: " in output.getvalue()  # what was done so far is still reported
    assert harness.entries("errors") == []  # the interrupt is not an application error
    assert not list(harness.church_dir.glob("*.part"))
    assert not list(harness.church_dir.glob("*.mp3"))
    assert not (harness.state / "lock").exists()


async def test_e21_after_disk_full_work_that_needs_no_disk_space_still_happens(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def full(client: httpx.AsyncClient, url: str, part: Path, *, clock: object) -> int:
        raise DiskFull("No space left on device")

    monkeypatch.setattr("sermon_crawler.app.downloads.download", full)
    harness.church_dir.mkdir(parents=True)
    (harness.church_dir / LIGHT_NAME).write_bytes(MP3_BYTES)  # waits behind the full-disk ones
    outcome = await harness.run(FakeSource([*numbered(DOWNLOAD_CONCURRENCY), LIGHT]))
    assert harness.kinds("errors") == ["disk_full"]
    assert "adopted 1" in outcome.output
    assert title_of(harness.church_dir / LIGHT_NAME) == "Example Sermon Thirty Six"


async def test_e18_a_ledger_owned_name_is_not_downloaded_over_even_when_the_file_is_missing(
    harness: Harness,
) -> None:
    with Ledger(harness.state / "state.db") as ledger:
        ledger.record_download(
            SermonKey("grace-fellowship", "999"),
            filename=LIGHT_NAME.upper(),
            audio_url="u",
            downloaded_at=START,
            audio_format=AudioFormat.MP3,
        )
    outcome = await harness.run(FakeSource([LIGHT]))
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["filename_collision"]
    assert harness.server.requests == []


async def test_e18_a_rename_onto_a_ledger_owned_name_is_refused(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source)
    new_name = f"{HEAD} - Example Sermon Renamed.mp3"
    with Ledger(harness.state / "state.db") as ledger:
        ledger.record_download(
            SermonKey("grace-fellowship", "999"),
            filename=new_name,
            audio_url="u",
            downloaded_at=START,
            audio_format=AudioFormat.MP3,
        )
    source.sermons = [make_sermon(title="Example Sermon Renamed")]
    outcome = await harness.run(source, refresh=True)
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["filename_collision"]
    assert (harness.church_dir / LIGHT_NAME).exists()
    assert not (harness.church_dir / new_name).exists()


async def test_e18_a_rename_onto_a_taken_name_is_refused(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source)
    new_name = f"{HEAD} - Example Sermon Renamed.mp3"
    (harness.church_dir / new_name).write_bytes(b"someone else's file")
    source.sermons = [make_sermon(title="Example Sermon Renamed")]
    outcome = await harness.run(source, refresh=True)
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["filename_collision"]
    assert (harness.church_dir / LIGHT_NAME).read_bytes().endswith(MP3_BYTES)
    assert (harness.church_dir / new_name).read_bytes() == b"someone else's file"


async def test_e32_a_failed_rename_of_the_finished_part_is_logged_and_cleaned_up(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Path.rename

    def locked(self: Path, target: Any) -> Path:
        if self.name.endswith(PART_SUFFIX):
            raise PermissionError(13, "The process cannot access the file")
        return original(self, target)

    monkeypatch.setattr(Path, "rename", locked)
    outcome = await harness.run(FakeSource([LIGHT]))
    assert outcome.code is ExitCode.ERRORS
    [entry] = harness.entries("errors")
    assert (entry["stage"], entry["kind"]) == ("download", "PermissionError")
    assert not list(harness.church_dir.iterdir())


async def test_e32_a_failed_rename_to_a_new_title_is_logged_and_keeps_the_old_file(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source)

    def exists(self: Path, target: Any) -> Path:
        raise FileExistsError(17, "Cannot create a file when that file already exists")

    monkeypatch.setattr(Path, "rename", exists)
    source.sermons = [make_sermon(title="Example Sermon Renamed")]
    outcome = await harness.run(source, refresh=True)
    assert outcome.code is ExitCode.ERRORS
    [entry] = harness.entries("errors")
    assert (entry["stage"], entry["kind"]) == ("download", "FileExistsError")
    assert [p.name for p in harness.church_dir.iterdir()] == [LIGHT_NAME]


async def test_e32_an_error_with_no_message_is_logged_under_its_type_name(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def silent(client: httpx.AsyncClient, url: str, part: Path, *, clock: object) -> int:
        raise RuntimeError

    monkeypatch.setattr("sermon_crawler.app.downloads.download", silent)
    await harness.run(FakeSource([LIGHT]))
    [entry] = harness.entries("errors")
    assert entry["message"] == "RuntimeError"


async def test_a_ledger_row_for_a_missing_file_is_downloaded_again(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source)
    (harness.church_dir / LIGHT_NAME).unlink()
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.OK
    assert "downloaded 1" in outcome.output
    assert (harness.church_dir / LIGHT_NAME).exists()
    assert len(harness.server.requests) == 2


def _tag_write_fails(cause: OSError, calls: list[Path]) -> Any:
    def failing(path: Path, sermon: object) -> None:
        calls.append(path)
        try:
            raise cause
        except OSError as exc:
            msg = f"{type(exc).__name__}: {exc}"
            raise TaggingFailed(msg) from exc

    return failing


async def test_e21_a_disk_full_tag_write_is_one_disk_full_error_and_stops_downloads(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Path] = []
    cause = OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr("sermon_crawler.app.downloads.write_tags", _tag_write_fails(cause, calls))
    outcome = await harness.run(FakeSource(numbered(6)))
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["disk_full"]
    assert len(harness.server.requests) <= DOWNLOAD_CONCURRENCY
    assert len(calls) <= DOWNLOAD_CONCURRENCY
    assert not list(harness.church_dir.iterdir())  # no final file, no .part


async def test_e21_many_renames_failing_their_tag_write_log_disk_full_once(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = FakeSource(numbered(5))
    await harness.run(source)
    source.sermons = [
        make_sermon(id=str(n), slug=f"s{n}", title=f"Renamed {n}", position=n) for n in range(1, 6)
    ]
    cause = OSError(errno.ENOSPC, "No space left on device")
    calls: list[Path] = []
    monkeypatch.setattr("sermon_crawler.app.downloads.write_tags", _tag_write_fails(cause, calls))
    outcome = await harness.run(source, refresh=True)
    assert outcome.code is ExitCode.ERRORS
    assert len(calls) == 5
    assert harness.kinds("errors") == ["disk_full"]


async def test_an_ordinary_tag_write_oserror_is_still_a_tagging_failure(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    cause = PermissionError(13, "Access is denied")
    monkeypatch.setattr("sermon_crawler.app.downloads.write_tags", _tag_write_fails(cause, []))
    await harness.run(FakeSource([LIGHT]))
    assert harness.kinds("errors") == ["TaggingFailed"]


async def test_a_failing_error_handler_stops_the_other_downloads_before_the_ledger_closes(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    sermons = numbered(DOWNLOAD_CONCURRENCY)
    failed = False
    original = RunLog._append

    def append(log: RunLog, path: Path, record: dict[str, Any]) -> None:
        nonlocal failed
        if not failed:
            failed = True
            msg = "No space left on device"
            raise OSError(msg)
        original(log, path, record)

    others = {audio_url_for(sermon.id) for sermon in sermons[1:]}
    started: list[str] = []
    cancelled: list[str] = []

    async def download_or_fail(
        client: httpx.AsyncClient, url: str, part: Path, *, clock: object
    ) -> int:
        if url == audio_url_for("1"):
            while len(started) < len(others):  # fail only once every other download is in flight
                await asyncio.sleep(0)
            raise httpx.ConnectError("site down")  # logged, and the log write then fails
        started.append(url)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(url)
            raise
        return 0

    monkeypatch.setattr(RunLog, "_append", append)
    monkeypatch.setattr("sermon_crawler.app.downloads.download", download_or_fail)
    with pytest.raises(OSError, match="No space left"):
        await harness.run(FakeSource(sermons))
    assert set(cancelled) == others  # cancelled before the ledger closed under them
    assert "ProgrammingError" not in harness.kinds("errors")
    assert harness.kinds("errors") == ["OSError"]
    assert not list(harness.church_dir.glob("*.part"))
    assert not list(harness.church_dir.glob("*.mp3"))  # the cancelled downloads wrote nothing
