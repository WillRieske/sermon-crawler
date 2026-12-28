import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

import sermon_crawler.storage.ledger as ledger_module
from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.sermon import SermonKey
from sermon_crawler.storage.ledger import (
    SCHEMA_VERSION,
    ArchiveRecord,
    DownloadRecord,
    Ledger,
    LedgerShapeUnexpected,
    LedgerTooNew,
)
from tests.factories import M1_SCHEMA, version_0_ledger
from tests.fakes import START

KEY = SermonKey("grace-fellowship", "10002")
PAGE = "https://grace.example.org/sermons/example-sermon-thirty-six/"


def test_records_and_reads_back_a_download(tmp_path: Path) -> None:
    with Ledger(tmp_path / "state.db") as ledger:
        assert ledger.download_record(KEY) is None
        ledger.record_download(
            KEY,
            filename="a.mp3",
            audio_url="https://x/a.mp3",
            downloaded_at=START,
            audio_format=AudioFormat.MP3,
        )
        assert ledger.download_record(KEY) == DownloadRecord(
            KEY, "a.mp3", "https://x/a.mp3", START, AudioFormat.MP3
        )


def test_recording_again_replaces_the_row(tmp_path: Path) -> None:
    later = START + timedelta(days=1)
    with Ledger(tmp_path / "state.db") as ledger:
        ledger.record_download(
            KEY, filename="a.mp3", audio_url="u", downloaded_at=START, audio_format=AudioFormat.MP3
        )
        ledger.record_download(
            KEY, filename="b.mp3", audio_url="u", downloaded_at=later, audio_format=AudioFormat.MP3
        )
        record = ledger.download_record(KEY)
    assert record is not None
    assert (record.filename, record.downloaded_at) == ("b.mp3", later)


def test_owner_of_is_case_insensitive_and_scoped_to_the_church(tmp_path: Path) -> None:
    with Ledger(tmp_path / "state.db") as ledger:
        ledger.record_download(
            KEY,
            filename="Grace.mp3",
            audio_url="u",
            downloaded_at=START,
            audio_format=AudioFormat.MP3,
        )
        assert ledger.owner_of("grace-fellowship", "grace.MP3") == KEY
        assert ledger.owner_of("another-church", "Grace.mp3") is None
        assert ledger.owner_of("grace-fellowship", "other.mp3") is None


def test_rows_persist_across_connections(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "state.db"
    with Ledger(path) as ledger:
        ledger.record_download(
            KEY, filename="a.mp3", audio_url="u", downloaded_at=START, audio_format=AudioFormat.MP3
        )
    with Ledger(path) as ledger:
        assert ledger.download_record(KEY) is not None


def test_a_failed_schema_creation_releases_the_connection(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    path.write_bytes(b"this is not a sqlite database" * 100)
    with pytest.raises(sqlite3.DatabaseError):
        Ledger(path)
    path.rename(tmp_path / "moved.db")  # fails on Windows if the connection leaked


def test_an_aware_datetime_with_a_utc_offset_round_trips(tmp_path: Path) -> None:
    eastern = datetime(2025, 9, 29, 9, 0, 3, tzinfo=timezone(timedelta(hours=-4)))
    with Ledger(tmp_path / "state.db") as ledger:
        ledger.record_download(
            KEY,
            filename="a.mp3",
            audio_url="u",
            downloaded_at=eastern,
            audio_format=AudioFormat.MP3,
        )
        record = ledger.download_record(KEY)
    assert record is not None
    assert record.downloaded_at == eastern
    assert record.downloaded_at.utcoffset() == timedelta(hours=-4)
    assert record.downloaded_at == eastern.astimezone(UTC)


def test_owner_of_follows_a_filename_that_moves_to_another_sermon(tmp_path: Path) -> None:
    other = SermonKey("grace-fellowship", "20000")
    with Ledger(tmp_path / "state.db") as ledger:
        ledger.record_download(
            KEY, filename="x.mp3", audio_url="u", downloaded_at=START, audio_format=AudioFormat.MP3
        )
        ledger.record_download(
            KEY, filename="y.mp3", audio_url="u", downloaded_at=START, audio_format=AudioFormat.MP3
        )
        ledger.record_download(
            other,
            filename="x.mp3",
            audio_url="u",
            downloaded_at=START,
            audio_format=AudioFormat.MP3,
        )
        assert ledger.owner_of("grace-fellowship", "x.mp3") == other
        assert ledger.owner_of("grace-fellowship", "y.mp3") == KEY


def test_records_and_reads_back_an_archive_status(tmp_path: Path) -> None:
    with Ledger(tmp_path / "state.db") as ledger:
        assert ledger.archive_record(PAGE) is None
        ledger.record_archive(
            PAGE, status="archived", snapshot_timestamp="20250929120000", checked_at=START
        )
        assert ledger.archive_record(PAGE) == ArchiveRecord(
            PAGE, "archived", "20250929120000", START
        )


def test_recording_an_archive_status_again_replaces_it(tmp_path: Path) -> None:
    later = START + timedelta(days=1)
    with Ledger(tmp_path / "state.db") as ledger:
        ledger.record_archive(PAGE, status="submitted", snapshot_timestamp=None, checked_at=START)
        ledger.record_archive(
            PAGE, status="archived", snapshot_timestamp="20261002080000", checked_at=later
        )
        assert ledger.archive_record(PAGE) == ArchiveRecord(
            PAGE, "archived", "20261002080000", later
        )


def test_an_m1_ledger_gains_the_archive_table_when_opened(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(M1_SCHEMA)
    with Ledger(path) as ledger:
        ledger.record_archive(PAGE, status="failed", snapshot_timestamp=None, checked_at=START)
        record = ledger.archive_record(PAGE)
    assert record is not None
    assert record.status == "failed"


def test_the_database_rejects_an_unknown_archive_status(tmp_path: Path) -> None:
    with (
        Ledger(tmp_path / "state.db") as ledger,
        pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"),
    ):
        ledger.record_archive(
            PAGE,
            status="done",  # type: ignore[arg-type]
            snapshot_timestamp=None,
            checked_at=START,
        )


def test_an_m1_ledger_keeps_its_downloads_when_opened(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(M1_SCHEMA)
        db.execute(
            "INSERT INTO downloads VALUES (?, ?, ?, ?, ?)",
            (KEY.church, KEY.sermon_id, "a.mp3", "https://x/a.mp3", START.isoformat()),
        )
        db.commit()
    with Ledger(path) as ledger:
        record = ledger.download_record(KEY)
    assert record is not None
    assert (record.filename, record.audio_url, record.downloaded_at) == (
        "a.mp3",
        "https://x/a.mp3",
        START,
    )


def test_a_stored_status_outside_the_known_set_is_refused_on_read(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    with Ledger(path):
        pass
    # Rebuild the table without its CHECK, as a hand-edited database might be.
    with closing(sqlite3.connect(path)) as db:
        db.executescript(
            "DROP TABLE archived_urls;"
            "CREATE TABLE archived_urls (url TEXT PRIMARY KEY, status TEXT NOT NULL,"
            " snapshot_timestamp TEXT, checked_at TEXT NOT NULL);"
        )
        db.execute(
            "INSERT INTO archived_urls VALUES (?, 'done', NULL, ?)", (PAGE, START.isoformat())
        )
        db.commit()
    with Ledger(path) as ledger, pytest.raises(ValueError, match="unknown archive status"):
        ledger.archive_record(PAGE)


def _user_version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as db:
        return int(db.execute("PRAGMA user_version").fetchone()[0])


def _column_types(path: Path) -> dict[str, str]:
    with closing(sqlite3.connect(path)) as db:
        return {row[1]: row[2] for row in db.execute("PRAGMA table_info(downloads)")}


def _version_0_ledger(path: Path) -> None:
    version_0_ledger(
        path,
        downloads=[(KEY.church, int(KEY.sermon_id), "a.mp3", "https://x/a.mp3", START.isoformat())],
        archived=[(PAGE, "archived", "20261002080000", START.isoformat())],
    )


def test_a_new_ledger_starts_at_the_current_schema_version(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    with Ledger(path):
        pass
    assert _user_version(path) == SCHEMA_VERSION == 1
    assert _column_types(path)["sermon_id"] == "TEXT"
    assert _column_types(path)["format"] == "TEXT"


def test_a_version_0_ledger_migrates_with_text_ids_and_every_download_an_mp3(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state.db"
    _version_0_ledger(path)
    with Ledger(path) as ledger:
        record = ledger.download_record(KEY)
        archived = ledger.archive_record(PAGE)
    assert record == DownloadRecord(KEY, "a.mp3", "https://x/a.mp3", START, AudioFormat.MP3)
    assert archived is not None
    assert archived.status == "archived"
    assert _user_version(path) == 1
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("SELECT sermon_id, typeof(sermon_id), format FROM downloads").fetchall()
    assert rows == [("10002", "text", "mp3")]


def test_reopening_a_migrated_ledger_keeps_its_rows_and_version(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _version_0_ledger(path)
    with Ledger(path):
        pass
    with Ledger(path) as ledger:
        record = ledger.download_record(KEY)
    assert record == DownloadRecord(KEY, "a.mp3", "https://x/a.mp3", START, AudioFormat.MP3)
    assert _user_version(path) == 1


def test_a_failed_migration_leaves_the_version_0_ledger_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.db"
    _version_0_ledger(path)
    monkeypatch.setattr(
        ledger_module, "_MIGRATE_0_TO_1", (*ledger_module._MIGRATE_0_TO_1, "NOT SQL")
    )
    with pytest.raises(sqlite3.OperationalError):
        Ledger(path)
    assert _user_version(path) == 0
    assert _column_types(path)["sermon_id"] == "INTEGER"
    assert "format" not in _column_types(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT sermon_id FROM downloads").fetchall() == [(10002,)]
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
    assert "downloads_v1" not in tables
    path.rename(tmp_path / "moved.db")  # fails on Windows if the connection leaked


def test_a_migration_error_that_already_rolled_back_surfaces_unmasked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.db"
    _version_0_ledger(path)
    rolls_back = (
        "CREATE TEMP TRIGGER refuse BEFORE INSERT ON downloads_v1 "
        "BEGIN SELECT RAISE(ROLLBACK, 'refused by trigger'); END"
    )
    steps = ledger_module._MIGRATE_0_TO_1
    monkeypatch.setattr(ledger_module, "_MIGRATE_0_TO_1", (steps[0], rolls_back, *steps[1:]))
    with pytest.raises(sqlite3.IntegrityError, match="refused by trigger"):
        Ledger(path)
    assert _user_version(path) == 0
    assert _column_types(path)["sermon_id"] == "INTEGER"


def test_a_failed_migration_creates_no_archive_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(M1_SCHEMA)
    monkeypatch.setattr(
        ledger_module, "_MIGRATE_0_TO_1", (*ledger_module._MIGRATE_0_TO_1, "NOT SQL")
    )
    with pytest.raises(sqlite3.OperationalError):
        Ledger(path)
    with closing(sqlite3.connect(path)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
    assert "archived_urls" not in tables


def test_e54_a_ledger_from_a_newer_version_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 2")
    with pytest.raises(LedgerTooNew) as caught:
        Ledger(path)
    assert caught.value.version == 2
    assert _user_version(path) == 2
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT name FROM sqlite_master").fetchall() == []
    path.rename(tmp_path / "moved.db")  # fails on Windows if the connection leaked


def test_records_and_reads_back_the_audio_format(tmp_path: Path) -> None:
    with Ledger(tmp_path / "state.db") as ledger:
        ledger.record_download(
            KEY,
            filename="a.wav",
            audio_url="https://x/a.wav",
            downloaded_at=START,
            audio_format=AudioFormat.WAV,
        )
        record = ledger.download_record(KEY)
    assert record is not None
    assert record.audio_format is AudioFormat.WAV


def test_the_database_rejects_an_unknown_format(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    with Ledger(path):
        pass
    with (
        closing(sqlite3.connect(path)) as db,
        pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"),
    ):
        db.execute(
            "INSERT INTO downloads VALUES (?, ?, ?, ?, ?, ?)",
            ("c", "1", "a.flac", "https://x/a.flac", START.isoformat(), "flac"),
        )


def test_a_non_numeric_text_sermon_id_round_trips(tmp_path: Path) -> None:
    key = SermonKey("grace-fellowship", "intro-2")
    with Ledger(tmp_path / "state.db") as ledger:
        ledger.record_download(
            key,
            filename="intro.mp3",
            audio_url="https://x/intro.mp3",
            downloaded_at=START,
            audio_format=AudioFormat.MP3,
        )
        record = ledger.download_record(key)
        owner = ledger.owner_of("grace-fellowship", "intro.mp3")
    assert record == DownloadRecord(key, "intro.mp3", "https://x/intro.mp3", START, AudioFormat.MP3)
    assert owner == key


def test_a_downloads_table_that_is_not_the_m2_layout_is_refused_untouched(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _version_0_ledger(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("ALTER TABLE downloads ADD COLUMN notes TEXT")
        db.commit()
    with pytest.raises(LedgerShapeUnexpected, match="notes"):
        Ledger(path)
    assert _user_version(path) == 0
    assert "notes" in _column_types(path)


def test_a_v1_ledger_whose_version_was_reset_is_refused_so_formats_are_not_lost(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state.db"
    with Ledger(path) as ledger:
        ledger.record_download(
            KEY,
            filename="a.wav",
            audio_url="u",
            downloaded_at=START,
            audio_format=AudioFormat.WAV,
        )
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 0")
    with pytest.raises(LedgerShapeUnexpected, match="format"):
        Ledger(path)


def test_a_second_opener_that_lost_the_race_leaves_the_migrated_rows_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.db"
    with Ledger(path) as ledger:
        ledger.record_download(
            KEY, filename="a.wav", audio_url="u", downloaded_at=START, audio_format=AudioFormat.WAV
        )
    real_prepare = ledger_module._prepare

    def stale_version_read(db: sqlite3.Connection) -> None:
        # The loser read version 0 before the winner committed; the planning re-check must
        # see version 1 and do nothing.
        ledger_module._in_one_transaction(db, ledger_module._migrate)

    monkeypatch.setattr(ledger_module, "_prepare", stale_version_read)
    with Ledger(path) as ledger:
        record = ledger.download_record(KEY)
    monkeypatch.setattr(ledger_module, "_prepare", real_prepare)
    assert record is not None
    assert record.audio_format is AudioFormat.WAV


def test_in_one_transaction_rolls_back_earlier_work_on_a_connection_that_stays_open() -> None:
    db = sqlite3.connect(":memory:")

    def work(connection: sqlite3.Connection) -> None:
        connection.execute("CREATE TABLE t (x)")
        connection.execute("NOT SQL")

    with pytest.raises(sqlite3.OperationalError):
        ledger_module._in_one_transaction(db, work)
    assert not db.in_transaction
    assert db.execute("SELECT name FROM sqlite_master").fetchall() == []
    db.close()


def test_a_failure_to_create_the_archive_table_leaves_a_pure_m1_ledger_at_version_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(M1_SCHEMA)
    monkeypatch.setattr(ledger_module, "_ARCHIVED_URLS", "NOT SQL")
    with pytest.raises(sqlite3.OperationalError):
        Ledger(path)
    assert _user_version(path) == 0
    assert _column_types(path)["sermon_id"] == "INTEGER"


def test_schema_version_reads_without_migrating(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _version_0_ledger(path)
    assert ledger_module.schema_version(path) == 0
    assert _user_version(path) == 0
