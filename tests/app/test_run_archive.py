import asyncio
import datetime as dt
import io
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from sermon_crawler.app.archiving import Kind, plan_jobs, require_wayback
from sermon_crawler.app.context import Deps, ExitCode, FetchOptions, Resolution, RunContext
from sermon_crawler.app.run_log import RunLog
from sermon_crawler.archive import wayback as wayback_module
from sermon_crawler.archive.credentials import IaKeys
from sermon_crawler.archive.wayback import CdxUnreadable, Wayback
from sermon_crawler.config import (
    ARCHIVE_CONCURRENCY,
    SLOT_WAIT_SECONDS,
    SUBMITS_PER_MINUTE_ANONYMOUS,
    SUBMITS_PER_MINUTE_WITH_KEYS,
    TARGET_RATE_LIMIT_WAIT_SECONDS,
)
from sermon_crawler.domain.sermon import Series, Sermon
from sermon_crawler.sources.protocol import NoAudio
from sermon_crawler.storage.ledger import ArchiveStatus, Ledger
from sermon_crawler.storage.paths import LibraryPaths
from tests.app.conftest import Harness
from tests.factories import CHURCH, SERIES_ONE, make_sermon
from tests.fakes import START, FakeClock, FakeSource, FakeWayback, audio_url_for

LIGHT = make_sermon()
OTHER = make_sermon(id="2", slug="other", title="Other", date=dt.date(2025, 9, 21), position=6)
LIGHT_MP3 = audio_url_for(LIGHT.id)
OTHER_MP3 = audio_url_for(OTHER.id)
PAGES = {LIGHT.page_url, OTHER.page_url}
MP3S = {LIGHT_MP3, OTHER_MP3}
SECRET = "s3cr3t-value"


def numbered(count: int) -> list[Sermon]:
    return [
        make_sermon(id=str(n), slug=f"s{n}", title=f"T{n}", position=n) for n in range(1, count + 1)
    ]


def status_of(harness: Harness, url: str) -> str | None:
    with Ledger(harness.state / "state.db") as ledger:
        record = ledger.archive_record(url)
    return None if record is None else record.status


def record(harness: Harness, url: str, status: ArchiveStatus) -> None:
    with Ledger(harness.state / "state.db") as ledger:
        ledger.record_archive(url, status=status, snapshot_timestamp=None, checked_at=START)


def entries_of_kind(harness: Harness, kind: str) -> list[dict[str, object]]:
    return [entry for entry in harness.entries("errors") if entry["kind"] == kind]


async def test_archives_every_sermon_page_and_mp3_pages_first(harness: Harness) -> None:
    outcome = await harness.run(FakeSource([LIGHT, OTHER]), archive=True)
    assert outcome.code is ExitCode.OK
    submitted = [url for url in harness.wayback.submitted_urls() if url in PAGES | MP3S]
    assert set(submitted[:2]) == PAGES
    assert set(submitted[2:]) == MP3S
    force_get = {url: flag for url, flag, _ in harness.wayback.submissions}
    assert {url: force_get[url] for url in PAGES} == dict.fromkeys(PAGES, False)
    assert {url: force_get[url] for url in MP3S} == dict.fromkeys(MP3S, True)
    assert all(status_of(harness, url) == "archived" for url in PAGES | MP3S)
    assert outcome.counts()["archived"] == 4
    assert outcome.counts()["downloaded"] == 2  # the download step ran alongside


async def test_a_url_archived_in_the_ledger_is_skipped_without_a_cdx_lookup(
    harness: Harness,
) -> None:
    record(harness, LIGHT.page_url, "archived")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert LIGHT.page_url not in harness.wayback.cdx_lookups
    assert LIGHT.page_url not in harness.wayback.submitted_urls()
    assert outcome.counts()["already archived"] == 1


@pytest.mark.parametrize("status", ["submitted", "failed"])
async def test_submitted_and_failed_urls_are_rechecked_against_cdx(
    harness: Harness, status: ArchiveStatus
) -> None:
    record(harness, LIGHT.page_url, status)
    harness.wayback.snapshots[LIGHT.page_url] = "20261001090000"
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert LIGHT.page_url in harness.wayback.cdx_lookups
    assert LIGHT.page_url not in harness.wayback.submitted_urls()
    assert status_of(harness, LIGHT.page_url) == "archived"
    assert outcome.code is ExitCode.OK


async def test_a_url_with_a_snapshot_is_recorded_archived_and_not_submitted(
    harness: Harness,
) -> None:
    harness.wayback.snapshots[LIGHT_MP3] = "20250101000000"
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert LIGHT_MP3 not in harness.wayback.submitted_urls()
    with Ledger(harness.state / "state.db") as ledger:
        saved = ledger.archive_record(LIGHT_MP3)
    assert saved is not None
    assert (saved.status, saved.snapshot_timestamp) == ("archived", "20250101000000")
    assert outcome.counts()["already archived"] == 1


async def test_a_second_identical_run_looks_up_and_submits_no_page_or_mp3(
    harness: Harness,
) -> None:
    source = FakeSource([LIGHT, OTHER])
    await harness.run(source, archive=True)
    lookups, submissions = len(harness.wayback.cdx_lookups), len(harness.wayback.submissions)
    second = await harness.run(source, archive=True)
    assert second.code is ExitCode.OK
    touched = set(harness.wayback.cdx_lookups[lookups:])
    touched |= set(harness.wayback.submitted_urls()[submissions:])
    assert not touched & (PAGES | MP3S)
    assert second.counts()["already archived"] == 4


async def test_each_url_is_archived_once_per_run(harness: Harness) -> None:
    source = FakeSource([LIGHT, OTHER], audio={OTHER.id: LIGHT_MP3})  # one mp3, two sermons
    await harness.run(source, archive_only=True)
    assert harness.wayback.submitted_urls().count(LIGHT_MP3) == 1


async def test_pages_are_archived_whatever_their_resolve_outcome(harness: Harness) -> None:
    source = FakeSource(
        [LIGHT, OTHER],
        audio={LIGHT.id: NoAudio("no audio"), OTHER.id: httpx.ConnectError("site down")},
    )
    outcome = await harness.run(source, archive_only=True)
    submitted = set(harness.wayback.submitted_urls())
    assert submitted >= PAGES
    assert not submitted & MP3S
    assert outcome.code is ExitCode.ERRORS  # the failed resolve is E15, not an archive error


@pytest.mark.parametrize(
    ("authenticated", "per_minute"),
    [(True, SUBMITS_PER_MINUTE_WITH_KEYS), (False, SUBMITS_PER_MINUTE_ANONYMOUS)],
)
async def test_submissions_never_exceed_the_per_minute_rate(
    harness: Harness, authenticated: bool, per_minute: int
) -> None:
    harness.wayback = FakeWayback(harness.clock, authenticated=authenticated)
    await harness.run(FakeSource(numbered(8)), archive_only=True)
    times = sorted(at for _, _, at in harness.wayback.submissions)
    assert len(times) >= 16
    # Any per_minute + 1 consecutive submissions span at least a minute.
    pairs = zip(times, times[per_minute:], strict=False)
    assert all(later - earlier >= timedelta(minutes=1) for earlier, later in pairs)


async def test_the_summary_shows_free_capture_slots_with_keys(harness: Harness) -> None:
    harness.wayback.slots = [7]
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert "Capture slots available: 7" in outcome.output


async def test_an_anonymous_capture_is_recorded_submitted(harness: Harness) -> None:
    harness.wayback = FakeWayback(harness.clock, authenticated=False)
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, LIGHT.page_url) == "submitted"
    assert outcome.counts()["archive submitted"] == 2  # the page and its mp3
    assert "Capture slots" not in outcome.output
    assert outcome.code is ExitCode.OK


@pytest.mark.parametrize(
    "failure", [httpx.ReadTimeout("CDX timed out"), CdxUnreadable("not a CDX record")]
)
async def test_e24_cdx_failure_does_not_submit(harness: Harness, failure: Exception) -> None:
    harness.wayback.cdx_errors[LIGHT.page_url] = failure
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert LIGHT.page_url not in harness.wayback.submitted_urls()
    assert status_of(harness, LIGHT.page_url) is None
    [entry] = entries_of_kind(harness, "cdx_failed")
    assert entry["url"] == LIGHT.page_url
    assert outcome.code is ExitCode.ERRORS


async def test_e25_a_failed_capture_is_recorded_failed_and_logged(harness: Harness) -> None:
    harness.wayback.script(LIGHT.page_url, "error:invalid-host-resolution")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, LIGHT.page_url) == "failed"
    [entry] = entries_of_kind(harness, "capture_failed")
    assert "error:invalid-host-resolution" in str(entry["message"])
    assert outcome.code is ExitCode.ERRORS


async def test_e25_an_anonymous_submit_answered_non_2xx_is_failed(harness: Harness) -> None:
    harness.wayback = FakeWayback(harness.clock, authenticated=False)
    harness.wayback.script(LIGHT.page_url, "http:403")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, LIGHT.page_url) == "failed"
    assert len(entries_of_kind(harness, "capture_failed")) == 1
    assert outcome.code is ExitCode.ERRORS


async def test_e26_a_capture_pending_after_fifteen_minutes_is_recorded_submitted(
    harness: Harness,
) -> None:
    harness.wayback.script(LIGHT.page_url, "pending")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, LIGHT.page_url) == "submitted"
    assert "capture_pending" in harness.kinds("warnings")
    assert outcome.code is ExitCode.OK


async def test_decision_4_an_unreadable_job_status_is_recorded_submitted_and_logged(
    harness: Harness,
) -> None:
    harness.wayback.script(LIGHT.page_url, "status-fails")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, LIGHT.page_url) == "submitted"  # the next run re-checks it
    [entry] = entries_of_kind(harness, "capture_status_unknown")
    assert "ReadTimeout" in str(entry["message"])
    assert outcome.counts()["archive submitted"] == 1
    assert outcome.code is ExitCode.ERRORS


async def test_a_success_without_a_timestamp_is_recorded_submitted_not_archived(
    harness: Harness,
) -> None:
    harness.wayback.script(LIGHT.page_url, "success-no-timestamp")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    with Ledger(harness.state / "state.db") as ledger:
        saved = ledger.archive_record(LIGHT.page_url)
    assert saved is not None
    assert (saved.status, saved.snapshot_timestamp) == ("submitted", None)  # re-checked next run
    [entry] = entries_of_kind(harness, "capture_status_unknown")
    assert "no valid snapshot timestamp" in str(entry["message"])
    assert outcome.counts()["archive submitted"] == 1


@pytest.mark.parametrize("step", ["refused:error:max-daily-bandwidth", "http:429"])
async def test_e27_a_daily_cap_stops_archiving_and_defers_the_remaining_mp3s(
    harness: Harness, step: str
) -> None:
    sermons = numbered(ARCHIVE_CONCURRENCY)  # every mp3 is in flight together
    first_mp3 = audio_url_for("1")
    harness.wayback.script(first_mp3, step)
    outcome = await harness.run(FakeSource(sermons), archive_only=True)
    submitted = harness.wayback.submitted_urls()
    assert {sermon.page_url for sermon in sermons} <= set(submitted)  # pages went first
    assert [url for url in submitted if url.endswith(".mp3")] == [first_mp3]
    assert harness.kinds("errors") == ["daily_cap"]  # logged once
    # All the mp3s were in flight when the cap hit: those queued behind the first at the
    # gate each get DAILY_CAP too, so every deferral is counted by _daily_cap, not by run()'s
    # count of jobs never started.
    assert [url for url in harness.wayback.cdx_lookups if url.endswith(".mp3")] == [
        audio_url_for(sermon.id) for sermon in sermons
    ]
    deferred = len(sermons)
    assert outcome.counts()["archive deferred"] == deferred
    assert all(status_of(harness, audio_url_for(sermon.id)) is None for sermon in sermons)
    expected = f"Daily archive cap reached; {deferred} URLs deferred to the next run."
    assert expected in outcome.output
    assert outcome.code is ExitCode.ERRORS


async def test_e32_an_unexpected_archive_error_is_logged_and_the_rest_continue(
    harness: Harness,
) -> None:
    harness.wayback.cdx_errors[LIGHT.page_url] = RuntimeError("boom")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    [entry] = entries_of_kind(harness, "RuntimeError")
    assert "Traceback" in str(entry["traceback"])
    assert LIGHT_MP3 in harness.wayback.submitted_urls()
    assert outcome.code is ExitCode.ERRORS


async def test_e33_no_free_slot_waits_then_submits_without_an_error(harness: Harness) -> None:
    harness.wayback.slots = [0, 0, 5]
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert harness.clock.sleeps.count(SLOT_WAIT_SECONDS) == 2
    assert status_of(harness, LIGHT.page_url) == "archived"
    assert harness.entries("errors") == []
    assert outcome.code is ExitCode.OK


async def test_e33_a_session_limit_refusal_resubmits_without_an_error(harness: Harness) -> None:
    harness.wayback.script(LIGHT.page_url, "refused:error:user-session-limit", "success")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert harness.wayback.submitted_urls().count(LIGHT.page_url) == 2
    assert status_of(harness, LIGHT.page_url) == "archived"
    assert harness.entries("errors") == []
    assert outcome.code is ExitCode.OK


async def test_e34_a_rate_limited_target_is_resubmitted_then_failed(harness: Harness) -> None:
    harness.wayback.script(LIGHT.page_url, "error:too-many-requests")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert harness.wayback.submitted_urls().count(LIGHT.page_url) == 3
    assert harness.clock.sleeps.count(TARGET_RATE_LIMIT_WAIT_SECONDS) == 2
    assert status_of(harness, LIGHT.page_url) == "failed"
    assert len(entries_of_kind(harness, "target_rate_limited")) == 1
    assert outcome.code is ExitCode.ERRORS


async def test_e35_a_url_capture_cap_is_recorded_failed_with_a_warning(harness: Harness) -> None:
    harness.wayback.script(LIGHT.page_url, "error:too-many-daily-captures")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, LIGHT.page_url) == "failed"
    assert "url_capture_cap" in harness.kinds("warnings")
    assert harness.entries("errors") == []
    assert outcome.code is ExitCode.OK


@pytest.mark.parametrize(
    ("archive", "index", "archive_only", "dry_run", "downloads", "indexes", "archives"),
    [
        (False, False, False, False, True, False, False),  # --no-archive
        (True, False, False, False, True, False, True),  # (no flags)
        (True, True, False, False, False, True, True),  # --index
        (False, True, False, False, False, True, False),  # --index --no-archive
        (True, False, True, False, False, False, True),  # --archive-only
        (True, False, False, True, False, False, False),  # --dry-run
        (True, False, True, True, False, False, False),  # --archive-only --dry-run
    ],
)
async def test_each_mode_downloads_indexes_and_archives_what_the_table_says(
    harness: Harness,
    archive: bool,
    index: bool,
    archive_only: bool,
    dry_run: bool,
    downloads: bool,
    indexes: bool,
    archives: bool,
) -> None:
    await harness.run(
        FakeSource([LIGHT]),
        archive=archive,
        index=index,
        archive_only=archive_only,
        dry_run=dry_run,
    )
    assert bool(harness.server.requests) is downloads
    assert (harness.church_dir / "index.csv").exists() is indexes
    assert bool(harness.wayback.submissions) is archives


async def _cancel_once_submitting(harness: Harness, run: asyncio.Task[object]) -> None:
    for _ in range(1000):
        if harness.wayback.submissions:
            break
        await asyncio.sleep(0)
    assert harness.wayback.submissions, "the capture never started"
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run


async def test_e31_ctrl_c_mid_capture_records_nothing_and_releases_the_lock(
    harness: Harness,
) -> None:
    harness.wayback.script(LIGHT.page_url, "hang")
    output = io.StringIO()
    run = asyncio.create_task(harness.run(FakeSource([LIGHT]), archive_only=True, out=output))
    await _cancel_once_submitting(harness, run)
    assert not (harness.state / "lock").exists()
    assert status_of(harness, LIGHT.page_url) is None
    # No download ran, so the message must not claim downloads were cleaned up.
    assert "Interrupted; captures not yet confirmed" in output.getvalue()
    assert "partial downloads" not in output.getvalue()
    # The run still reports what it did so far, and the interrupt itself is not an error.
    assert "Summary: " in output.getvalue()
    assert harness.entries("errors") == []


async def test_e31_ctrl_c_in_default_mode_says_what_both_steps_left_behind(
    harness: Harness,
) -> None:
    harness.wayback.script(LIGHT.page_url, "hang")

    async def stalled() -> AsyncIterator[bytes]:
        await asyncio.Event().wait()  # the download is still in flight when Ctrl+C arrives
        yield b""

    harness.server.overrides[audio_url_for(LIGHT.id)] = lambda: httpx.Response(
        200, headers={"Content-Type": "audio/mpeg"}, content=stalled()
    )
    output = io.StringIO()
    run = asyncio.create_task(harness.run(FakeSource([LIGHT]), archive=True, out=output))
    await _cancel_once_submitting(harness, run)
    assert (
        "Interrupted; partial downloads were removed, and captures not yet confirmed are "
        "checked again by the next run." in output.getvalue().splitlines()
    )
    assert "Summary: " in output.getvalue()
    assert harness.entries("errors") == []


@pytest.mark.parametrize("archive", [False, True])
async def test_ctrl_c_before_any_step_starts_prints_the_plain_interrupted_line(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, archive: bool
) -> None:
    started = asyncio.Event()

    async def hang(self: FakeSource, sermon: Sermon) -> str:
        started.set()
        await asyncio.Event().wait()
        return audio_url_for(sermon.id)

    monkeypatch.setattr(FakeSource, "resolve_audio_url", hang)
    output = io.StringIO()
    run = asyncio.create_task(
        harness.run(FakeSource([LIGHT]), index=True, archive=archive, out=output)
    )
    await asyncio.wait_for(started.wait(), 5)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    # Interrupted while resolving, so no download or capture had begun, whatever was requested.
    assert "Interrupted." in output.getvalue().splitlines()
    assert "partial downloads" not in output.getvalue()
    assert "captures not yet confirmed" not in output.getvalue()


def test_require_wayback_refuses_a_run_without_a_wayback_client(tmp_path: Path) -> None:
    ctx = RunContext(
        options=FetchOptions(church=CHURCH, archive=True),
        deps=Deps(source=FakeSource([]), client=httpx.AsyncClient(), clock=FakeClock()),
        paths=LibraryPaths(tmp_path, CHURCH),
        log=RunLog(tmp_path / "run", CHURCH.slug, FakeClock()),
        stamp="stamp",
        out=io.StringIO(),
    )
    with pytest.raises(ValueError, match=r"needs Deps\.wayback"):
        require_wayback(ctx)


async def test_a_run_without_a_wayback_client_is_refused_before_any_step_starts(
    harness: Harness,
) -> None:
    """The pre-check keeps the download step from starting and then being cancelled."""
    with pytest.raises(ValueError, match=r"needs Deps\.wayback"):
        await harness.run(FakeSource([LIGHT]), archive=True, without_wayback=True)
    assert harness.server.requests == []
    assert not (harness.state / "lock").exists()
    assert harness.kinds("errors") == ["ValueError"]  # the refusal itself, logged once


def unrecorded(harness: Harness, sermons: list[Sermon]) -> set[str]:
    """Every page and mp3 URL of ``sermons`` that has no ledger record."""
    urls = {sermon.page_url for sermon in sermons} | {audio_url_for(s.id) for s in sermons}
    return {url for url in urls if status_of(harness, url) is None}


async def test_e27_a_cap_defers_the_mp3s_that_never_got_a_worker(harness: Harness) -> None:
    """More mp3s than workers: the surplus is deferred by ``run()``'s count, not by the gate."""
    sermons = numbered(ARCHIVE_CONCURRENCY * 2)
    first_mp3 = audio_url_for("1")
    harness.wayback.script(first_mp3, "refused:error:max-daily-bandwidth")
    outcome = await harness.run(FakeSource(sermons), archive_only=True)
    mp3_lookups = [url for url in harness.wayback.cdx_lookups if url.endswith(".mp3")]
    # Only the mp3s a worker had picked up were looked up; the rest were never started.
    assert len(mp3_lookups) == ARCHIVE_CONCURRENCY
    assert [url for url in harness.wayback.submitted_urls() if url.endswith(".mp3")] == [first_mp3]
    assert outcome.counts()["archive deferred"] == len(sermons)
    assert len(unrecorded(harness, sermons)) == len(sermons)  # exactly the deferred mp3s
    assert f"{len(sermons)} URLs deferred" in outcome.output


async def test_e27_a_cap_hit_among_the_pages_defers_every_mp3_without_looking_them_up(
    harness: Harness,
) -> None:
    sermons = numbered(ARCHIVE_CONCURRENCY * 2)
    harness.wayback.script(sermons[0].page_url, "refused:error:max-daily-bandwidth")
    outcome = await harness.run(FakeSource(sermons), archive_only=True)
    assert [url for url in harness.wayback.cdx_lookups if url.endswith(".mp3")] == []
    assert [url for url in harness.wayback.submitted_urls() if url.endswith(".mp3")] == []
    # Every URL left without a record was deferred, once: pages not reached and all the mp3s.
    deferred = unrecorded(harness, sermons)
    assert {audio_url_for(sermon.id) for sermon in sermons} <= deferred
    assert outcome.counts()["archive deferred"] == len(deferred)


class _FailsOnce:
    """Makes the run log's first write fail, as a full disk would."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.failed = False
        original = RunLog._append

        def append(log: RunLog, path: Path, record: dict[str, Any]) -> None:
            if not self.failed:
                self.failed = True
                msg = "No space left on device"
                raise OSError(msg)
            original(log, path, record)

        monkeypatch.setattr(RunLog, "_append", append)


async def test_a_failing_error_handler_stops_the_other_workers_before_the_ledger_closes(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    sermons = numbered(8)
    siblings = {sermon.page_url for sermon in sermons[1:]}
    hung: list[str] = []
    cancelled: list[str] = []
    original_submit = harness.wayback.submit
    original_newest = harness.wayback.newest_snapshot

    async def submit(url: str, *, force_get: bool) -> str | None:
        if url in siblings:
            hung.append(url)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.append(url)
                raise
        return await original_submit(url, force_get=force_get)

    async def newest_snapshot(url: str) -> str | None:
        if url == sermons[0].page_url:
            while not hung:  # fail only once a sibling is in flight
                await asyncio.sleep(0)
            msg = "boom"
            raise RuntimeError(msg)
        return await original_newest(url)

    monkeypatch.setattr(harness.wayback, "submit", submit)
    monkeypatch.setattr(harness.wayback, "newest_snapshot", newest_snapshot)
    failure = _FailsOnce(monkeypatch)
    outcome = await harness.run(FakeSource(sermons), archive_only=True)
    assert failure.failed
    assert hung
    assert cancelled == hung  # every sibling in flight was cancelled before the run moved on
    kinds = harness.kinds("errors")
    assert "ProgrammingError" not in kinds  # no worker outlived the ledger
    assert kinds == ["OSError"]  # the handler's own failure, logged by the step
    # What the summary printed is what the log holds.
    assert outcome.counts()["errors"] == len(harness.entries("errors"))
    # The pages and mp3s the failed worker left unstarted are reported, not silently dropped.
    assert outcome.counts()["archive deferred"] >= len(sermons) - 3


@pytest.mark.parametrize("archive", [True, False])
async def test_a_step_crash_is_logged_and_summarised_before_it_reaches_the_caller(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, archive: bool
) -> None:
    async def crash(*_args: object) -> None:
        msg = "download exploded"
        raise RuntimeError(msg)

    monkeypatch.setattr("sermon_crawler.app.run.download_step", crash)
    output = io.StringIO()
    with pytest.raises(RuntimeError, match="download exploded"):
        await harness.run(FakeSource([LIGHT]), archive=archive, out=output)
    [entry] = harness.entries("errors")
    assert (entry["stage"], entry["kind"]) == ("run", "RuntimeError")
    assert "Traceback" in str(entry["traceback"])
    assert "Summary: " in output.getvalue()
    assert "errors 1" in output.getvalue()


async def test_two_steps_crashing_together_are_each_logged(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def download_crash(*_args: object) -> None:
        msg = "download exploded"
        raise RuntimeError(msg)

    async def archive_crash(*_args: object) -> None:
        msg = "archive exploded"
        raise ValueError(msg)

    monkeypatch.setattr("sermon_crawler.app.run.download_step", download_crash)
    monkeypatch.setattr("sermon_crawler.app.run.archive_step", archive_crash)
    with pytest.raises(ExceptionGroup) as raised:
        await harness.run(FakeSource([LIGHT]), archive=True)
    assert {type(crash) for crash in raised.value.exceptions} == {RuntimeError, ValueError}
    assert sorted(harness.kinds("errors")) == ["RuntimeError", "ValueError"]


async def test_a_crash_while_logging_a_crash_does_not_mask_it(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def crash(*_args: object) -> None:
        msg = "download exploded"
        raise RuntimeError(msg)

    def unwritable(log: RunLog, path: Path, record: dict[str, Any]) -> None:
        msg = "No space left on device"
        raise OSError(msg)

    monkeypatch.setattr("sermon_crawler.app.run.download_step", crash)
    monkeypatch.setattr(RunLog, "_append", unwritable)
    with pytest.raises(RuntimeError, match="download exploded"):
        await harness.run(FakeSource([LIGHT]))


async def test_the_ia_secret_never_reaches_the_logs_or_the_output(
    harness: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    def archive_org(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/cdx/"):
            return httpx.Response(200, text="")  # no snapshot, so every URL is submitted
        return httpx.Response(502, text="Bad Gateway")  # user status and submit both fail

    async with httpx.AsyncClient(transport=httpx.MockTransport(archive_org)) as client:
        wayback = Wayback(client, harness.clock, IaKeys("acc355", SECRET))
        outcome = await harness.run(FakeSource([LIGHT]), archive_only=True, wayback=wayback)
    assert outcome.code is ExitCode.ERRORS  # each submission failed (E25)
    logs = "".join(
        path.read_text(encoding="utf-8") for path in (harness.state / "runs").rglob("*.jsonl")
    )
    console = capsys.readouterr()
    assert SECRET not in logs + outcome.output + console.out + console.err


async def test_a_secret_the_http_library_refuses_never_reaches_the_logs(
    harness: Harness, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """h11 refuses a header with a line break and quotes the whole value in its error.

    ``load_keys`` stops such a secret first; this is the second line of defence, and needs a
    real transport (MockTransport never builds the request the way h11 does).
    """

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    base = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    monkeypatch.setattr(wayback_module, "CDX_URL", f"{base}/cdx/search/cdx")
    monkeypatch.setattr(wayback_module, "SAVE_URL", f"{base}/save")
    monkeypatch.setattr(wayback_module, "STATUS_URL", f"{base}/save/status")
    secret = "TOPSECRETVALUE"
    try:
        async with httpx.AsyncClient() as client:
            wayback = Wayback(client, harness.clock, IaKeys("acc355", f"{secret}\nx"))
            outcome = await harness.run(FakeSource([LIGHT]), archive_only=True, wayback=wayback)
    finally:
        server.close()
        await server.wait_closed()
    assert outcome.code is ExitCode.ERRORS
    [entry, *_] = entries_of_kind(harness, "capture_failed")
    assert "LocalProtocolError" in str(entry["message"])  # the path under test ran
    logs = "".join(
        path.read_text(encoding="utf-8") for path in (harness.state / "runs").rglob("*.jsonl")
    )
    console = capsys.readouterr()
    assert secret not in logs + outcome.output + console.out + console.err


@pytest.mark.parametrize("archive", [True, False])
async def test_a_download_step_crash_reaches_the_caller_as_the_original_error(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, archive: bool
) -> None:
    async def crash(*_args: object) -> None:
        msg = "download exploded"
        raise RuntimeError(msg)

    monkeypatch.setattr("sermon_crawler.app.run.download_step", crash)
    with pytest.raises(RuntimeError, match="download exploded"):
        await harness.run(FakeSource([LIGHT]), archive=archive)
    assert not (harness.state / "lock").exists()


async def test_an_archive_slot_read_crash_is_logged_and_downloads_finish(
    harness: Harness,
) -> None:
    harness.wayback.slots_error = RuntimeError("slots exploded")
    outcome = await harness.run(FakeSource([LIGHT]), archive=True)
    # The fake's slot error also fails each job's pre-submit read (E32 per job); the final
    # entry, with no URL, is the end-of-run slot read.
    errors = harness.entries("errors")
    assert {entry["kind"] for entry in errors} == {"RuntimeError"}
    assert errors[-1]["url"] is None
    assert outcome.counts()["downloaded"] == 1
    assert outcome.code is ExitCode.ERRORS


async def test_an_archive_ledger_failure_is_logged_and_downloads_finish(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_path: object) -> Ledger:
        msg = "ledger would not open"
        raise OSError(msg)

    monkeypatch.setattr("sermon_crawler.app.archiving.Ledger", broken)
    outcome = await harness.run(FakeSource([LIGHT]), archive=True)
    assert [entry["kind"] for entry in harness.entries("errors")] == ["OSError"]
    assert outcome.counts()["downloaded"] == 1
    assert outcome.code is ExitCode.ERRORS


ROMANS = Series(
    id="503", name="Romans", slug="romans", url="https://grace.example.org/sermons/series/romans/"
)
ROMANS_SERMON = make_sermon(
    id="9000",
    slug="example-sermon-fifty",
    title="Example Sermon Fifty",
    series=ROMANS,
    date=dt.date(2024, 3, 10),
    position=1,
    series_size=1,
)
SERIES_URL = SERIES_ONE.url


def listing_html(*sermons: Sermon) -> str:
    """A fake snapshot: one sermon URL per line (FakeSource.parse_series_listing)."""
    return "\n".join(sermon.page_url for sermon in sermons)


async def test_series_pages_go_first_and_are_checked_once_per_series(harness: Harness) -> None:
    source = FakeSource([LIGHT, OTHER, ROMANS_SERMON])
    outcome = await harness.run(source, archive_only=True)
    assert sorted(source.listing_calls) == sorted([SERIES_URL, ROMANS.url])
    assert set(harness.wayback.submitted_urls()[:2]) == {SERIES_URL, ROMANS.url}
    assert outcome.counts()["series resaved"] == 2  # neither had a snapshot
    assert outcome.code is ExitCode.OK


class SlowListingSource(FakeSource):
    """A live series page slower than a CDX lookup, as it is against a real church site."""

    async def series_listing(self, series: Series) -> frozenset[str]:
        for _ in range(5):
            await asyncio.sleep(0)  # hand the loop to the other workers
        return await super().series_listing(series)


async def test_a_slow_series_page_is_still_submitted_before_any_sermon_page(
    harness: Harness,
) -> None:
    """Queue order alone would let a page job, with fewer awaits, reach the gate first."""
    await harness.run(SlowListingSource([LIGHT, OTHER]), archive_only=True)
    assert harness.wayback.submitted_urls()[0] == SERIES_URL


async def test_a_series_page_matching_its_snapshot_is_left_alone(harness: Harness) -> None:
    harness.wayback.snapshots[SERIES_URL] = "20251001000000"
    harness.wayback.snapshot_html[SERIES_URL] = listing_html(LIGHT, OTHER)
    outcome = await harness.run(FakeSource([LIGHT, OTHER]), archive_only=True)
    assert SERIES_URL not in harness.wayback.submitted_urls()
    with Ledger(harness.state / "state.db") as ledger:
        saved = ledger.archive_record(SERIES_URL)
    assert saved is not None
    assert (saved.status, saved.snapshot_timestamp) == ("archived", "20251001000000")
    assert outcome.counts()["series fresh"] == 1


async def test_a_series_page_that_changed_since_its_snapshot_is_saved_again(
    harness: Harness,
) -> None:
    harness.wayback.snapshots[SERIES_URL] = "20250902000000"
    harness.wayback.snapshot_html[SERIES_URL] = listing_html(OTHER)  # LIGHT was preached since
    outcome = await harness.run(FakeSource([LIGHT, OTHER]), archive_only=True)
    assert SERIES_URL in harness.wayback.submitted_urls()
    assert status_of(harness, SERIES_URL) == "archived"
    assert outcome.counts()["series resaved"] == 1


async def test_series_pages_are_rechecked_every_run(harness: Harness) -> None:
    harness.wayback.live_pages[SERIES_URL] = listing_html(LIGHT, OTHER)
    source = FakeSource([LIGHT, OTHER])
    await harness.run(source, archive_only=True)  # no snapshot yet: saved
    submissions = len(harness.wayback.submissions)
    second = await harness.run(source, archive_only=True)
    assert source.listing_calls == [SERIES_URL, SERIES_URL]  # checked again despite the ledger
    assert len(harness.wayback.submissions) == submissions  # now fresh: nothing submitted
    assert second.counts()["series fresh"] == 1
    assert second.code is ExitCode.OK


async def test_a_live_series_page_that_cannot_be_read_is_not_saved(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    source.listings[SERIES_URL] = httpx.ConnectError("site down")
    outcome = await harness.run(source, archive_only=True)
    assert SERIES_URL not in harness.wayback.submitted_urls()
    assert len(entries_of_kind(harness, "series_listing_failed")) == 1
    assert status_of(harness, SERIES_URL) is None  # nothing recorded: the next run tries again
    assert outcome.code is ExitCode.ERRORS


async def test_a_live_series_page_with_unreadable_content_is_logged_by_kind(
    harness: Harness,
) -> None:
    source = FakeSource([LIGHT])
    source.listings[SERIES_URL] = ValueError("not a series page")
    outcome = await harness.run(source, archive_only=True)
    assert SERIES_URL not in harness.wayback.submitted_urls()
    assert len(entries_of_kind(harness, "series_listing_failed")) == 1
    assert entries_of_kind(harness, "ValueError") == []  # not mistaken for an E32 bug
    assert status_of(harness, SERIES_URL) is None
    assert outcome.code is ExitCode.ERRORS


async def test_a_cdx_failure_on_a_series_page_does_not_submit_it(harness: Harness) -> None:
    harness.wayback.cdx_errors[SERIES_URL] = httpx.ReadTimeout("CDX timed out")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert SERIES_URL not in harness.wayback.submitted_urls()
    assert [entry["url"] for entry in entries_of_kind(harness, "cdx_failed")] == [SERIES_URL]
    assert outcome.code is ExitCode.ERRORS


async def test_e28_an_empty_live_series_listing_is_not_saved(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    source.listings[SERIES_URL] = frozenset()
    outcome = await harness.run(source, archive_only=True)
    assert SERIES_URL not in harness.wayback.submitted_urls()
    [entry] = entries_of_kind(harness, "series_listing_empty")
    assert entry["url"] == SERIES_URL
    assert outcome.code is ExitCode.ERRORS


async def test_e29_a_series_snapshot_that_cannot_be_fetched_is_not_saved(
    harness: Harness,
) -> None:
    harness.wayback.snapshots[SERIES_URL] = "20250902000000"
    harness.wayback.snapshot_errors[SERIES_URL] = httpx.ReadTimeout("snapshot timed out")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert SERIES_URL not in harness.wayback.submitted_urls()
    assert len(entries_of_kind(harness, "snapshot_unavailable")) == 1
    assert status_of(harness, SERIES_URL) is None  # no ledger row: the next run tries again
    assert outcome.code is ExitCode.ERRORS


async def test_series_saves_that_stay_unconfirmed_still_count_as_resaved(
    harness: Harness,
) -> None:
    """``series resaved`` counts saves SPN2 accepted, confirmed or not (see Counters)."""
    harness.wayback.script(SERIES_URL, "pending")
    harness.wayback.script(ROMANS.url, "status-fails")
    outcome = await harness.run(FakeSource([LIGHT, ROMANS_SERMON]), archive_only=True)
    assert status_of(harness, SERIES_URL) == "submitted"
    assert status_of(harness, ROMANS.url) == "submitted"
    counts = outcome.counts()
    assert counts["series resaved"] == 2
    assert counts["archive submitted"] == 0  # the unconfirmed saves were series pages
    assert counts["archived"] == 4  # the two sermon pages and their two mp3s


async def test_a_series_save_that_fails_is_not_counted_as_resaved(harness: Harness) -> None:
    harness.wayback.script(SERIES_URL, "error:invalid-host-resolution")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, SERIES_URL) == "failed"
    assert outcome.counts()["series resaved"] == 0


async def test_e30_an_unparseable_series_snapshot_is_saved_with_a_warning(
    harness: Harness,
) -> None:
    harness.wayback.snapshots[SERIES_URL] = "20250902000000"
    harness.wayback.snapshot_html[SERIES_URL] = ""  # lists no sermons
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert SERIES_URL in harness.wayback.submitted_urls()
    assert "snapshot_unparseable" in harness.kinds("warnings")
    assert outcome.code is ExitCode.OK


def test_plan_jobs_lists_series_then_pages_then_mp3s_each_url_once() -> None:
    first, second, third = numbered(3)
    shared = audio_url_for("1")
    resolutions = {
        first.key: Resolution("ok", shared),
        second.key: Resolution("ok", shared),  # the same mp3 as the first sermon
        third.key: Resolution("no_audio"),  # no mp3 to archive
    }
    assert first.series is not None
    jobs = plan_jobs([first, second, third], resolutions)
    assert [(job.kind, job.url) for job in jobs] == [
        (Kind.SERIES, first.series.url),  # the three sermons share one series page
        (Kind.PAGE, first.page_url),
        (Kind.PAGE, second.page_url),
        (Kind.PAGE, third.page_url),
        (Kind.AUDIO, shared),
    ]
    assert [job.sermon_id for job in jobs] == [None, "1", "2", "3", "1"]
    assert jobs[0].series == first.series


async def test_a_transient_log_failure_does_not_stop_the_other_crashes_being_logged(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def download_crash(*_args: object) -> None:
        msg = "download exploded"
        raise RuntimeError(msg)

    async def archive_crash(*_args: object) -> None:
        msg = "archive exploded"
        raise ValueError(msg)

    monkeypatch.setattr("sermon_crawler.app.run.download_step", download_crash)
    monkeypatch.setattr("sermon_crawler.app.run.archive_step", archive_crash)
    failure = _FailsOnce(monkeypatch)  # the first crash's log write fails
    with pytest.raises(ExceptionGroup):
        await harness.run(FakeSource([LIGHT]), archive=True)
    assert failure.failed
    assert len(harness.entries("errors")) == 1  # the second crash still reached errors.jsonl


async def test_a_broken_output_does_not_replace_the_crash_it_reports(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    class SummaryFails(io.StringIO):
        def write(self, text: str) -> int:
            if "Summary" in text:
                msg = "stdout closed"
                raise OSError(msg)
            return super().write(text)

    async def crash(*_args: object) -> None:
        msg = "download exploded"
        raise RuntimeError(msg)

    monkeypatch.setattr("sermon_crawler.app.run.download_step", crash)
    with pytest.raises(RuntimeError, match="download exploded"):
        await harness.run(FakeSource([LIGHT]), out=SummaryFails())
    assert len(harness.entries("errors")) == 1


async def test_ctrl_c_after_the_downloads_finished_does_not_claim_partial_downloads(
    harness: Harness,
) -> None:
    harness.wayback.script(LIGHT.page_url, "hang")
    output = io.StringIO()
    run = asyncio.create_task(harness.run(FakeSource([LIGHT]), archive=True, out=output))
    for _ in range(2000):
        if harness.wayback.submissions and any(harness.church_dir.glob("*.mp3")):
            break
        await asyncio.sleep(0)
    assert list(harness.church_dir.glob("*.mp3")), "the download never finished"
    for _ in range(1000):  # let the download step return
        await asyncio.sleep(0)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert "partial downloads" not in output.getvalue()
    assert "Interrupted; captures not yet confirmed" in output.getvalue()


def test_a_sermon_without_a_series_plans_no_series_page() -> None:
    sermon = make_sermon(series=None, position=None, series_size=None)
    jobs = plan_jobs([sermon], {sermon.key: Resolution("ok", audio_url_for(sermon.id))})
    assert [job.kind for job in jobs] == [Kind.PAGE, Kind.AUDIO]
