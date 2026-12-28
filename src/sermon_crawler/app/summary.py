"""The end-of-run summary (spec section 5, step 7)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

from sermon_crawler.app.run_log import RunLog


@dataclass
class Counters:
    """What a run did.

    ``matched`` (sermons that passed the filter) and ``archive_submitted`` (submissions
    accepted but awaiting confirmation) are not in spec step 7's list of summary fields;
    they are shown on purpose — ``matched`` as the denominator for other counts,
    ``archive_submitted`` to track submissions pending confirmation.
    """

    matched: int = 0
    downloaded: int = 0
    renamed: int = 0
    adopted: int = 0
    skipped: int = 0
    indexed: int = 0
    no_audio: int = 0
    archived: int = 0
    already_archived: int = 0
    archive_submitted: int = 0  # accepted but unconfirmed: anonymous, pending, or unknown
    archive_deferred: int = 0
    series_fresh: int = 0  # series pages whose newest snapshot was still current
    # Series pages saved again this run: every save Save Page Now accepted, confirmed or not
    # (a pending or unreadable job still counts, and the next run re-checks it).
    series_resaved: int = 0


def render_summary(
    counters: Counters,
    log: RunLog,
    index_written: Path | None,
    *,
    capture_slots: int | None = None,
    archive_capped: bool = False,
) -> list[str]:
    """Summary lines: one line of counts, the archive state, then what was written."""
    counts = ", ".join(
        f"{name.replace('_', ' ')} {value}" for name, value in asdict(counters).items()
    )
    lines = [f"Summary: {counts}, warnings {log.warning_count}, errors {log.error_count}"]
    if capture_slots is not None:
        lines.append(f"Capture slots available: {capture_slots}")
    if archive_capped:
        lines.append(
            f"Daily archive cap reached; {counters.archive_deferred} URLs deferred to the next run."
        )
    if index_written is not None:
        lines.append(f"Index: {index_written}")
    if log.warnings_path.exists():
        lines.append(f"Warning log: {log.warnings_path}")
    if log.errors_path.exists():
        lines.append(f"Error log: {log.errors_path}")
    return lines
