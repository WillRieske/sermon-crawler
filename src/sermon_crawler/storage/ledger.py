"""The SQLite ledger at ``.state/state.db`` (spec section 4.3)."""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.sermon import SermonKey

SCHEMA_VERSION = 1  # PRAGMA user_version; 0 is the M1/M2 layout (extension spec section 3.5)

_DOWNLOADS = """
CREATE TABLE {name} (
    church TEXT NOT NULL,
    sermon_id TEXT NOT NULL,
    filename TEXT NOT NULL COLLATE NOCASE,
    audio_url TEXT NOT NULL,
    downloaded_at TEXT NOT NULL,
    format TEXT NOT NULL DEFAULT 'mp3' CHECK (format IN ('mp3', 'wav', 'm4a')),
    PRIMARY KEY (church, sermon_id)
)
"""
_ARCHIVED_URLS = """
CREATE TABLE IF NOT EXISTS archived_urls (
    url TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('archived', 'submitted', 'failed')),
    snapshot_timestamp TEXT,
    checked_at TEXT NOT NULL
)
"""
#: Version 0 to 1: ids become text (1234 becomes '1234'); every existing download is an mp3.
_MIGRATE_0_TO_1: tuple[str, ...] = (
    _DOWNLOADS.format(name="downloads_v1"),
    "INSERT INTO downloads_v1 (church, sermon_id, filename, audio_url, downloaded_at) "
    "SELECT church, CAST(sermon_id AS TEXT), filename, audio_url, downloaded_at FROM downloads",
    "DROP TABLE downloads",
    "ALTER TABLE downloads_v1 RENAME TO downloads",
)


class LedgerTooNew(Exception):
    """``state.db`` was written by a newer sermon-crawler (extension spec E54)."""

    def __init__(self, version: int) -> None:
        super().__init__(
            f"state.db has schema version {version}; this version knows up to {SCHEMA_VERSION}"
        )
        self.version = version


class LedgerShapeUnexpected(Exception):
    """``downloads`` is not the M1/M2 table, so migrating it could lose data."""

    def __init__(self, columns: Sequence[str]) -> None:
        super().__init__(
            f"state.db has a downloads table with columns {', '.join(columns)}, not the "
            "layout this version upgrades; it was changed outside sermon-crawler. "
            "Restore it from a backup, or move state.db aside to rebuild the ledger."
        )


_M2_COLUMNS = frozenset({"church", "sermon_id", "filename", "audio_url", "downloaded_at"})


def schema_version(path: Path) -> int:
    """``state.db``'s schema version, read without changing the file."""
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return int(db.execute("PRAGMA user_version").fetchone()[0])
    finally:
        db.close()


def _prepare(db: sqlite3.Connection) -> None:
    """Bring ``db`` to SCHEMA_VERSION, or refuse it when it is newer (E54)."""
    version = int(db.execute("PRAGMA user_version").fetchone()[0])
    if version > SCHEMA_VERSION:
        raise LedgerTooNew(version)
    if version < SCHEMA_VERSION:
        _in_one_transaction(db, _migrate)


def _migrate(db: sqlite3.Connection) -> None:
    """Upgrade to SCHEMA_VERSION; runs inside the transaction, so it re-reads what it plans on."""
    version = int(db.execute("PRAGMA user_version").fetchone()[0])
    if version > SCHEMA_VERSION:
        raise LedgerTooNew(version)
    if version == SCHEMA_VERSION:  # another process finished the upgrade first
        return
    columns = [row[1] for row in db.execute("PRAGMA table_info(downloads)")]
    if columns and set(columns) != _M2_COLUMNS:
        raise LedgerShapeUnexpected(columns)
    steps = _MIGRATE_0_TO_1 if columns else (_DOWNLOADS.format(name="downloads"),)
    for statement in (*steps, _ARCHIVED_URLS, f"PRAGMA user_version = {SCHEMA_VERSION}"):
        db.execute(statement)


def _in_one_transaction(db: sqlite3.Connection, work: Callable[[sqlite3.Connection], None]) -> None:
    """Run ``work`` so that everything it does takes effect or none of it does.

    Python's sqlite3 opens no transaction before DDL, so the connection is switched to
    autocommit for the duration and the transaction is begun and ended by hand.
    """
    db.isolation_level = None
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            work(db)
        except BaseException:
            if db.in_transaction:  # some errors (a trigger's RAISE(ROLLBACK)) already rolled back
                db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")
    finally:
        db.isolation_level = "DEFERRED"  # the default ("") that every other method relies on


@dataclass(frozen=True)
class DownloadRecord:
    """A sermon this library holds, the filename it holds it under, and its format."""

    key: SermonKey
    filename: str
    audio_url: str
    downloaded_at: dt.datetime
    audio_format: AudioFormat


ArchiveStatus = Literal["archived", "submitted", "failed"]


@dataclass(frozen=True)
class ArchiveRecord:
    """What the last check learned about a URL's Wayback capture (spec section 4.3).

    Only ``archived`` is final; ``submitted`` and ``failed`` are re-checked by the next run.
    """

    url: str
    status: ArchiveStatus
    snapshot_timestamp: str | None
    checked_at: dt.datetime


class Ledger:
    """What the library has downloaded. Only completed work is ever recorded.

    Uses SQLite's default rollback journal on purpose: one process writes at a time (the library
    lock), so WAL's extra ``-wal``/``-shm`` files would add clutter for no benefit.
    """

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        try:
            _prepare(self._db)
        except BaseException:
            self._db.close()
            raise

    def __enter__(self) -> Ledger:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the database connection."""
        self._db.close()

    def download_record(self, key: SermonKey) -> DownloadRecord | None:
        """Return the sermon's download record, if any."""
        row = self._db.execute(
            "SELECT filename, audio_url, downloaded_at, format FROM downloads "
            "WHERE church = ? AND sermon_id = ?",
            (key.church, key.sermon_id),
        ).fetchone()
        if row is None:
            return None
        return DownloadRecord(
            key, row[0], row[1], dt.datetime.fromisoformat(row[2]), AudioFormat(row[3])
        )

    def owner_of(self, church: str, filename: str) -> SermonKey | None:
        """Return which sermon holds ``filename`` (case-insensitive), if any."""
        row = self._db.execute(
            "SELECT sermon_id FROM downloads WHERE church = ? AND filename = ?",
            (church, filename),
        ).fetchone()
        return None if row is None else SermonKey(church, str(row[0]))

    def record_download(
        self,
        key: SermonKey,
        *,
        filename: str,
        audio_url: str,
        downloaded_at: dt.datetime,
        audio_format: AudioFormat,
    ) -> None:
        """Insert or replace the sermon's download record."""
        with self._db:
            self._db.execute(
                "INSERT INTO downloads "
                "(church, sermon_id, filename, audio_url, downloaded_at, format) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (church, sermon_id) DO UPDATE SET filename = excluded.filename, "
                "audio_url = excluded.audio_url, downloaded_at = excluded.downloaded_at, "
                "format = excluded.format",
                (
                    key.church,
                    key.sermon_id,
                    filename,
                    audio_url,
                    downloaded_at.isoformat(),
                    audio_format.value,
                ),
            )

    def archive_record(self, url: str) -> ArchiveRecord | None:
        """Return the URL's archive record, if any."""
        row = self._db.execute(
            "SELECT status, snapshot_timestamp, checked_at FROM archived_urls WHERE url = ?",
            (url,),
        ).fetchone()
        if row is None:
            return None
        # The CHECK constraint keeps status within ArchiveStatus; this guards a database that
        # was edited by hand or built outside this schema.
        if row[0] not in get_args(ArchiveStatus):
            raise ValueError(f"unknown archive status {row[0]!r} stored for {url}")
        return ArchiveRecord(url, row[0], row[1], dt.datetime.fromisoformat(row[2]))

    def record_archive(
        self,
        url: str,
        *,
        status: ArchiveStatus,
        snapshot_timestamp: str | None,
        checked_at: dt.datetime,
    ) -> None:
        """Insert or replace the URL's archive record."""
        with self._db:
            self._db.execute(
                "INSERT INTO archived_urls (url, status, snapshot_timestamp, checked_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT (url) DO UPDATE SET status = excluded.status, "
                "snapshot_timestamp = excluded.snapshot_timestamp, "
                "checked_at = excluded.checked_at",
                (url, status, snapshot_timestamp, checked_at.isoformat()),
            )
