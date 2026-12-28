"""Shared state for one ``sermons fetch`` run."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Literal, TextIO

import httpx
import psutil

from sermon_crawler.app.run_log import RunLog
from sermon_crawler.app.summary import Counters
from sermon_crawler.archive.credentials import IaKeys
from sermon_crawler.archive.wayback import WaybackApi
from sermon_crawler.clock import Clock
from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.church import Church
from sermon_crawler.domain.filters import SermonFilter
from sermon_crawler.domain.naming import MAX_PATH_CHARS, Filename, build_filename, utf16_length
from sermon_crawler.domain.sermon import Sermon
from sermon_crawler.sources.protocol import SermonSource
from sermon_crawler.storage.paths import LibraryPaths


class ExitCode(IntEnum):
    """Process exit codes (spec section 6)."""

    OK = 0
    ERRORS = 1
    USAGE = 2
    ABORTED = 3
    INTERRUPTED = 130


@dataclass(frozen=True)
class FetchOptions:
    """What the user asked for.

    ``archive`` defaults to False, so options built in code archive only when asked; the
    CLI turns it on unless ``--no-archive`` is given (spec section 5).
    """

    church: Church
    sermon_filter: SermonFilter = field(default_factory=SermonFilter)
    out_dir: Path = Path("sermons")
    refresh: bool = False
    dry_run: bool = False
    index: bool = False
    archive: bool = False
    archive_only: bool = False
    ia_keys: IaKeys | None = None

    def __post_init__(self) -> None:
        if self.archive_only and (self.index or not self.archive):
            msg = "archive_only needs archive on and index off (spec section 5, E1)"
            raise ValueError(msg)


def process_start_time(pid: int) -> float | None:
    """When ``pid`` started, or None if it cannot be read; tells a reused PID from the original."""
    try:
        return psutil.Process(pid).create_time()
    except psutil.Error:  # NoSuchProcess, AccessDenied, ZombieProcess: the PID may have exited
        return None


@dataclass(frozen=True)
class Deps:
    """Collaborators, injected so tests can replace every one."""

    source: SermonSource
    client: httpx.AsyncClient
    clock: Clock
    pid_alive: Callable[[int], bool] = psutil.pid_exists
    process_started: Callable[[int], float | None] = process_start_time
    max_path: int = MAX_PATH_CHARS
    wayback: WaybackApi | None = None


AudioStatus = Literal["ok", "no_audio", "error"]


@dataclass(frozen=True)
class Resolution:
    """The outcome of looking up one sermon's mp3 URL (spec section 5, step 3)."""

    status: AudioStatus
    audio_url: str | None = None


@dataclass
class RunContext:
    """Everything a step needs."""

    options: FetchOptions
    deps: Deps
    paths: LibraryPaths
    log: RunLog
    stamp: str
    out: TextIO
    counters: Counters = field(default_factory=Counters)
    index_written: Path | None = None
    archive_capped: bool = False
    capture_slots: int | None = None
    # What actually began, so an interrupted run says only what it left behind.
    downloads_started: bool = False
    archive_started: bool = False

    def say(self, line: str) -> None:
        """Print a line of user-facing output."""
        print(line, file=self.out)

    def filename_for(self, sermon: Sermon, fmt: AudioFormat) -> Filename:
        """The sermon's library filename for a ``fmt`` file; raises FilenameTooLong (E20)."""
        return build_filename(
            sermon,
            fmt,
            directory_length=utf16_length(str(self.paths.church_dir.absolute())),
            max_path=self.deps.max_path,
        )
