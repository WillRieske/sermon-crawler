"""Run-level harness: a temp library, a fake clock, and a fake mp3 host."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

import pytest

from sermon_crawler.app.context import Deps, ExitCode, FetchOptions
from sermon_crawler.app.run import run_fetch
from sermon_crawler.archive.wayback import WaybackApi
from sermon_crawler.domain.filters import SermonFilter
from sermon_crawler.domain.naming import MAX_PATH_CHARS
from tests.factories import CHURCH
from tests.fakes import FakeClock, FakeSource, FakeWayback, Mp3Server

Level = Literal["errors", "warnings"]


@dataclass(frozen=True)
class RunOutcome:
    code: ExitCode
    output: str

    def counts(self) -> dict[str, int]:
        """The summary line's counts by name, e.g. ``counts()["already archived"]``."""
        line = next(text for text in self.output.splitlines() if text.startswith("Summary: "))
        pairs = (item.rsplit(" ", 1) for item in line.removeprefix("Summary: ").split(", "))
        return {name: int(value) for name, value in pairs}


@dataclass
class Harness:
    root: Path
    clock: FakeClock = field(default_factory=FakeClock)
    server: Mp3Server = field(default_factory=Mp3Server)
    live_pids: set[int] = field(default_factory=set)
    wayback: FakeWayback = field(init=False)

    def __post_init__(self) -> None:
        self.wayback = FakeWayback(self.clock)

    @property
    def library(self) -> Path:
        return self.root / "library"

    @property
    def church_dir(self) -> Path:
        return self.library / CHURCH.name

    @property
    def state(self) -> Path:
        return self.library / ".state"

    async def run(
        self,
        source: FakeSource,
        *,
        sermon_filter: SermonFilter | None = None,
        refresh: bool = False,
        dry_run: bool = False,
        index: bool = False,
        max_path: int = MAX_PATH_CHARS,
        archive: bool = False,
        archive_only: bool = False,
        wayback: WaybackApi | None = None,
        without_wayback: bool = False,
        out: io.StringIO | None = None,
    ) -> RunOutcome:
        """Run one fetch. Pass ``out`` to read the output even when the run is cancelled.

        ``without_wayback`` runs with ``Deps.wayback`` unset, which ``wayback=None`` cannot say:
        that means "use the harness's fake".
        """
        self.clock.current += timedelta(minutes=1)  # each run gets its own log folder
        out = io.StringIO() if out is None else out
        options = FetchOptions(
            church=source.church,
            sermon_filter=sermon_filter or SermonFilter(),
            out_dir=self.library,
            refresh=refresh,
            dry_run=dry_run,
            index=index,
            archive=archive or archive_only,
            archive_only=archive_only,
        )
        async with self.server.client() as client:
            deps = Deps(
                source=source,
                client=client,
                clock=self.clock,
                pid_alive=self.live_pids.__contains__,
                max_path=max_path,
                wayback=None if without_wayback else (self.wayback if wayback is None else wayback),
            )
            code = await run_fetch(options, deps, out)
        return RunOutcome(code, out.getvalue())

    def entries(self, level: Level) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for path in sorted((self.state / "runs").glob(f"*/{level}.jsonl")):
            found.extend(json.loads(line) for line in path.read_text(encoding="utf-8").splitlines())
        return found

    def kinds(self, level: Level) -> list[str]:
        return [entry["kind"] for entry in self.entries(level)]


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path)
