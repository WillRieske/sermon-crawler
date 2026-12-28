import datetime as dt
from datetime import timedelta

import httpx

from sermon_crawler.app.context import ExitCode
from sermon_crawler.domain.filters import SermonFilter
from sermon_crawler.sources.protocol import NoAudio
from tests.app.conftest import Harness
from tests.factories import BOB, LIGHT_NAME, make_sermon
from tests.fakes import FakeSource

LIGHT = make_sermon()
OTHER = make_sermon(
    id="2", slug="other", title="Other", speaker=BOB, date=dt.date(2025, 9, 21), position=6
)


async def test_dry_run_prints_target_filenames_without_resolving(harness: Harness) -> None:
    source = FakeSource([LIGHT, OTHER])
    outcome = await harness.run(source, dry_run=True)
    assert outcome.code is ExitCode.OK
    assert "Matched 2 sermons." in outcome.output
    assert LIGHT_NAME in outcome.output
    assert source.resolved == []


async def test_filters_choose_the_sermons(harness: Harness) -> None:
    outcome = await harness.run(
        FakeSource([LIGHT, OTHER]), sermon_filter=SermonFilter(speakers=("bob",)), dry_run=True
    )
    assert "Matched 1 sermons." in outcome.output
    assert "Other.mp3" in outcome.output
    assert LIGHT_NAME not in outcome.output


async def test_e2_unknown_speaker_is_a_usage_error_listing_valid_names(harness: Harness) -> None:
    outcome = await harness.run(FakeSource([LIGHT]), sermon_filter=SermonFilter(speakers=("bbo",)))
    assert outcome.code is ExitCode.USAGE
    assert "No speaker matches 'bbo'." in outcome.output
    assert "Example Pastor E" in outcome.output


async def test_e2_unknown_series_is_a_usage_error(harness: Harness) -> None:
    outcome = await harness.run(
        FakeSource([LIGHT]), sermon_filter=SermonFilter(series=("genisis",))
    )
    assert outcome.code is ExitCode.USAGE
    assert "No series matches 'genisis'." in outcome.output
    assert "Example Series One" in outcome.output


async def test_e3_a_live_lock_aborts_before_any_work(harness: Harness) -> None:
    harness.state.mkdir(parents=True)
    (harness.state / "lock").write_text("4242", encoding="ascii")
    harness.live_pids.add(4242)
    source = FakeSource([LIGHT])
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.ABORTED
    assert "in use by process 4242" in outcome.output
    assert source.catalog_builds == 0
    assert (harness.state / "lock").read_text(encoding="ascii") == "4242"


async def test_e4_a_dead_process_lock_is_taken_over(harness: Harness) -> None:
    harness.state.mkdir(parents=True)
    (harness.state / "lock").write_text("4242", encoding="ascii")
    outcome = await harness.run(FakeSource([LIGHT]), dry_run=True)
    assert outcome.code is ExitCode.OK
    assert harness.kinds("warnings") == ["stale_lock"]
    assert not (harness.state / "lock").exists()


async def test_e5_leftover_part_files_are_deleted(harness: Harness) -> None:
    harness.church_dir.mkdir(parents=True)
    part = harness.church_dir / "x.mp3.part"
    part.write_bytes(b"x")
    await harness.run(FakeSource([LIGHT]), dry_run=True)
    assert not part.exists()
    assert harness.kinds("warnings") == ["stale_part_removed"]


async def test_catalog_cache_is_reused_within_twelve_hours(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source, dry_run=True)
    await harness.run(source, dry_run=True)
    assert source.catalog_builds == 1


async def test_refresh_stale_or_incomplete_caches_are_rebuilt(harness: Harness) -> None:
    source = FakeSource([LIGHT], complete=False)
    await harness.run(source, dry_run=True)
    await harness.run(source, dry_run=True)
    assert source.catalog_builds == 2  # incomplete caches are never trusted
    source.complete = True
    await harness.run(source, dry_run=True)
    await harness.run(source, dry_run=True)
    assert source.catalog_builds == 3
    await harness.run(source, dry_run=True, refresh=True)
    assert source.catalog_builds == 4
    harness.clock.current += timedelta(hours=12)
    await harness.run(source, dry_run=True)
    assert source.catalog_builds == 5


async def test_e6_a_corrupt_cache_is_ignored_and_rebuilt(harness: Harness) -> None:
    cache = harness.state / "catalog" / "grace-fellowship.json"
    cache.parent.mkdir(parents=True)
    cache.write_text("{not json", encoding="utf-8")
    source = FakeSource([LIGHT])
    outcome = await harness.run(source, dry_run=True)
    assert outcome.code is ExitCode.OK
    assert source.catalog_builds == 1
    assert harness.kinds("warnings") == ["catalog_cache_invalid"]


async def test_e7_api_failure_falls_back_to_the_stale_cache(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source, dry_run=True)
    harness.clock.current += timedelta(hours=13)
    source.fail_catalog = True
    outcome = await harness.run(source, dry_run=True)
    assert outcome.code is ExitCode.OK
    assert LIGHT_NAME in outcome.output
    assert harness.kinds("warnings") == ["catalog_stale"]


async def test_e8_api_failure_without_a_cache_aborts(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    source.fail_catalog = True
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.ABORTED
    assert harness.kinds("errors") == ["catalog_unavailable"]


async def test_e14_no_audio_is_a_warning_not_an_error(harness: Harness) -> None:
    source = FakeSource([LIGHT], audio={LIGHT.id: NoAudio("no <audio> source")})
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.OK
    assert harness.kinds("warnings") == ["no_audio"]
    assert harness.kinds("errors") == []
    assert "no audio 1" in outcome.output


async def test_e15_a_failed_sermon_page_is_an_error(harness: Harness) -> None:
    source = FakeSource([LIGHT], audio={LIGHT.id: httpx.ConnectError("refused")})
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.ERRORS
    [entry] = harness.entries("errors")
    assert entry["kind"] == "ConnectError"
    assert (entry["stage"], entry["sermon_id"]) == ("resolve", "10002")


async def test_e32_an_unexpected_exception_is_logged_with_its_traceback(harness: Harness) -> None:
    source = FakeSource([LIGHT, OTHER], audio={LIGHT.id: RuntimeError("bug")})
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.ERRORS
    [entry] = harness.entries("errors")
    assert entry["kind"] == "RuntimeError"
    assert "Traceback" in entry["traceback"]
    assert sorted(source.resolved) == ["10002", "2"]


async def test_logs_exist_only_when_something_was_logged(harness: Harness) -> None:
    await harness.run(FakeSource([LIGHT]), dry_run=True)
    assert not list((harness.state / "runs").glob("*/*.jsonl"))
