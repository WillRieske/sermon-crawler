"""Where the library keeps everything (spec section 4.3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sermon_crawler.domain.church import Church


@dataclass(frozen=True)
class LibraryPaths:
    """Paths inside one library for one church."""

    root: Path
    church: Church

    @property
    def church_dir(self) -> Path:
        """Folder holding the church's mp3s and index."""
        return self.root / self.church.name

    @property
    def state(self) -> Path:
        """The ``.state`` folder."""
        return self.root / ".state"

    @property
    def lock(self) -> Path:
        """The library lock file."""
        return self.state / "lock"

    @property
    def catalog(self) -> Path:
        """The church's catalog cache."""
        return self.state / "catalog" / f"{self.church.slug}.json"

    @property
    def ledger(self) -> Path:
        """The SQLite ledger."""
        return self.state / "state.db"

    @property
    def index(self) -> Path:
        """The church's CSV index."""
        return self.church_dir / "index.csv"

    def run_dir(self, stamp: str) -> Path:
        """Folder for one run's logs."""
        return self.state / "runs" / stamp

    def fallback_index(self, stamp: str) -> Path:
        """Where a run writes its index when ``index.csv`` cannot be used (E22, E23)."""
        return self.church_dir / f"index.{stamp}.csv"


def run_stamp(now: datetime) -> str:
    """A filesystem-safe UTC timestamp naming a run, e.g. ``2026-10-01T12-00-00``."""
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H-%M-%S")
