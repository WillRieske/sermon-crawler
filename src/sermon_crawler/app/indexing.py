"""Step 4 in ``--index`` mode: the CSV table of contents (spec section 5.1)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from sermon_crawler.app.context import Resolution, RunContext
from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.naming import FilenameTooLong
from sermon_crawler.domain.sermon import Sermon, SermonKey
from sermon_crawler.storage.index_file import (
    IndexRow,
    IndexUnreadable,
    build_row,
    merge_rows,
    read_index,
    write_index,
)
from sermon_crawler.storage.ledger import Ledger

STAGE = "index"


def index_step(
    ctx: RunContext, sermons: Sequence[Sermon], resolutions: Mapping[SermonKey, Resolution]
) -> None:
    """Merge every matched sermon into the index; never lose the run's rows (E22, E23)."""
    now = ctx.deps.clock.now()
    formats = _downloaded_formats(ctx, sermons)
    rows = [
        build_row(
            sermon,
            filename=_filename(ctx, sermon, formats.get(sermon.key, AudioFormat.MP3)),
            audio_format=formats.get(sermon.key),
            audio_url=resolutions[sermon.key].audio_url,
            audio_status=resolutions[sermon.key].status,
            indexed_at=now,
        )
        for sermon in sermons
    ]
    primary = ctx.paths.index
    fallback = ctx.paths.fallback_index(ctx.stamp)
    target = primary
    try:
        existing = read_index(primary)
    except IndexUnreadable as exc:
        ctx.log.error(
            STAGE,
            "IndexUnreadable",
            f"{primary} could not be read ({exc}); left it alone and wrote {fallback.name}",
        )
        existing, target = {}, fallback
    except OSError as exc:  # read_index deliberately lets I/O errors through (e.g. a locked file)
        ctx.log.error(
            STAGE,
            type(exc).__name__,
            f"could not read {primary} ({exc}); left it alone and wrote {fallback.name}",
        )
        existing, target = {}, fallback
    written = _write(ctx, target, fallback, merge_rows(existing, rows))
    if written is not None:
        ctx.index_written = written
        ctx.counters.indexed = len(rows)


def _write(ctx: RunContext, target: Path, fallback: Path, rows: list[IndexRow]) -> Path | None:
    try:
        write_index(target, rows)
        return target
    except OSError as exc:
        if target == fallback:
            ctx.log.error(STAGE, type(exc).__name__, f"could not write {target}: {exc}")
            return None
        ctx.log.error(
            STAGE,
            type(exc).__name__,
            f"could not replace {target} ({exc}); writing {fallback.name} instead",
        )
    try:
        write_index(fallback, rows)
    except OSError as exc:
        ctx.log.error(STAGE, type(exc).__name__, f"could not write {fallback}: {exc}")
        return None
    return fallback


def _downloaded_formats(ctx: RunContext, sermons: Sequence[Sermon]) -> dict[SermonKey, AudioFormat]:
    """The format of each sermon already in the library; none before the first download."""
    if not ctx.paths.ledger.exists():
        return {}
    with Ledger(ctx.paths.ledger) as ledger:
        records = [ledger.download_record(sermon.key) for sermon in sermons]
    return {record.key: record.audio_format for record in records if record is not None}


def _filename(ctx: RunContext, sermon: Sermon, fmt: AudioFormat) -> str:
    """The sermon's library name, logged like download mode does (E19, E20); "" if none fits."""
    try:
        filename = ctx.filename_for(sermon, fmt)
    except FilenameTooLong as exc:
        ctx.log.error(STAGE, "FilenameTooLong", str(exc), sermon_id=sermon.id, url=sermon.page_url)
        return ""
    if filename.title_truncated:
        ctx.log.warning(
            STAGE,
            "title_truncated",
            f"title shortened to fit the path limit: {filename.name}",
            sermon_id=sermon.id,
            url=sermon.page_url,
        )
    return filename.name
