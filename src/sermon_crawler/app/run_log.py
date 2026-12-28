"""Per-run error and warning logs (spec section 6)."""

from __future__ import annotations

import json
import traceback
from pathlib import Path
from typing import Any

import structlog

from sermon_crawler.clock import Clock

console = structlog.get_logger("sermon_crawler.run")


class RunLog:
    """Writes ``errors.jsonl`` and ``warnings.jsonl``; each file appears on its first line.

    ``run_dir`` is created lazily too, so a clean run leaves no empty run folder behind.
    """

    def __init__(self, run_dir: Path, church_slug: str, clock: Clock) -> None:
        self.run_dir = run_dir
        self.errors_path = run_dir / "errors.jsonl"
        self.warnings_path = run_dir / "warnings.jsonl"
        self.error_count = 0
        self.warning_count = 0
        self._church = church_slug
        self._clock = clock

    def error(
        self,
        stage: str,
        kind: str,
        message: str,
        *,
        sermon_id: str | None = None,
        url: str | None = None,
        traceback: str | None = None,
    ) -> None:
        """Record a failure the run recovered from."""
        record = self._record(stage, kind, message, sermon_id, url)
        if traceback is not None:
            record["traceback"] = traceback
        self._append(self.errors_path, record)
        self.error_count += 1
        console.error(message, stage=stage, kind=kind, sermon_id=sermon_id, url=url)

    def unexpected(
        self,
        stage: str,
        exc: BaseException,
        *,
        sermon_id: str | None = None,
        url: str | None = None,
    ) -> None:
        """Record an exception no handler expected (E32): the type is the kind; adds a traceback."""
        self.error(
            stage,
            type(exc).__name__,
            str(exc) or type(exc).__name__,
            sermon_id=sermon_id,
            url=url,
            traceback="".join(traceback.format_exception(exc)),
        )

    def warning(
        self,
        stage: str,
        kind: str,
        message: str,
        *,
        sermon_id: str | None = None,
        url: str | None = None,
    ) -> None:
        """Record a notable condition that is not a failure."""
        self._append(self.warnings_path, self._record(stage, kind, message, sermon_id, url))
        self.warning_count += 1
        console.warning(message, stage=stage, kind=kind, sermon_id=sermon_id, url=url)

    def _record(
        self, stage: str, kind: str, message: str, sermon_id: str | None, url: str | None
    ) -> dict[str, Any]:
        return {
            "timestamp": self._clock.now().isoformat(),
            "church": self._church,
            "sermon_id": sermon_id,
            "stage": stage,
            "url": url,
            "kind": kind,
            "message": message,
        }

    def _append(self, path: Path, record: dict[str, Any]) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
