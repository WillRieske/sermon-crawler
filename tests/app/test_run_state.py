"""``state.db`` at run level: the M2 migration and E54 (extension spec section 3.5)."""

import sqlite3
from contextlib import closing

from sermon_crawler.app.context import ExitCode
from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.naming import build_filename, utf16_length
from tests.app.conftest import Harness
from tests.factories import make_sermon, version_0_ledger
from tests.fakes import MP3_BYTES, START, FakeSource, audio_url_for


async def test_e54_a_ledger_from_a_newer_version_exits_2_before_any_network_call(
    harness: Harness,
) -> None:
    harness.state.mkdir(parents=True)
    with closing(sqlite3.connect(harness.state / "state.db")) as db:
        db.execute("PRAGMA user_version = 2")
    source = FakeSource([make_sermon()])
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.USAGE
    assert "newer sermon-crawler" in outcome.output
    assert "Upgrade sermon-crawler" in outcome.output
    assert source.catalog_builds == 0
    assert source.resolved == []
    with closing(sqlite3.connect(harness.state / "state.db")) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        assert db.execute("SELECT name FROM sqlite_master").fetchall() == []


async def test_a_library_from_m2_migrates_and_keeps_its_downloads(harness: Harness) -> None:
    sermon = make_sermon()
    folder = utf16_length(str(harness.church_dir.absolute()))
    name = build_filename(sermon, AudioFormat.MP3, directory_length=folder).name
    harness.church_dir.mkdir(parents=True)
    (harness.church_dir / name).write_bytes(MP3_BYTES)
    harness.state.mkdir(parents=True)
    version_0_ledger(
        harness.state / "state.db",
        downloads=[
            (sermon.church.slug, int(sermon.id), name, audio_url_for(sermon.id), START.isoformat())
        ],
    )
    outcome = await harness.run(FakeSource([sermon]))
    assert outcome.code is ExitCode.OK, outcome.output
    assert outcome.counts()["skipped"] == 1
    assert outcome.counts()["downloaded"] == 0
    with closing(sqlite3.connect(harness.state / "state.db")) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        rows = db.execute("SELECT sermon_id, typeof(sermon_id), format FROM downloads").fetchall()
    assert rows == [(sermon.id, "text", "mp3")]


async def test_a_dry_run_on_a_library_without_a_ledger_creates_none(harness: Harness) -> None:
    outcome = await harness.run(FakeSource([make_sermon()]), dry_run=True)
    assert outcome.code is ExitCode.OK, outcome.output
    assert not (harness.state / "state.db").exists()


async def test_a_dry_run_does_not_upgrade_an_older_ledger(harness: Harness) -> None:
    harness.state.mkdir(parents=True)
    version_0_ledger(harness.state / "state.db")
    outcome = await harness.run(FakeSource([make_sermon()]), dry_run=True)
    assert outcome.code is ExitCode.OK, outcome.output
    with closing(sqlite3.connect(harness.state / "state.db")) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (0,)
        assert db.execute("SELECT typeof(sermon_id) FROM downloads").fetchall() == []


async def test_a_dry_run_still_refuses_a_newer_ledger(harness: Harness) -> None:
    harness.state.mkdir(parents=True)
    with closing(sqlite3.connect(harness.state / "state.db")) as db:
        db.execute("PRAGMA user_version = 2")
    outcome = await harness.run(FakeSource([make_sermon()]), dry_run=True)
    assert outcome.code is ExitCode.USAGE
    assert "newer sermon-crawler" in outcome.output


async def test_a_ledger_in_an_unexpected_shape_exits_2_untouched(harness: Harness) -> None:
    harness.state.mkdir(parents=True)
    version_0_ledger(harness.state / "state.db")
    with closing(sqlite3.connect(harness.state / "state.db")) as db:
        db.execute("ALTER TABLE downloads ADD COLUMN notes TEXT")
        db.commit()
    source = FakeSource([make_sermon()])
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.USAGE
    assert "changed outside sermon-crawler" in outcome.output
    assert source.catalog_builds == 0
