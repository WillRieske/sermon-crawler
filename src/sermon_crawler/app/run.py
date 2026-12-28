"""One ``sermons fetch`` run (spec section 5)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TextIO

import structlog

from sermon_crawler.app.archiving import archive_step, require_wayback
from sermon_crawler.app.catalog import load_catalog_for_run
from sermon_crawler.app.context import Deps, ExitCode, FetchOptions, RunContext
from sermon_crawler.app.crashes import crashes_of, sole_crash
from sermon_crawler.app.downloads import download_step
from sermon_crawler.app.indexing import index_step
from sermon_crawler.app.lock import LibraryLock, LibraryLocked
from sermon_crawler.app.resolve import resolve_all
from sermon_crawler.app.run_log import RunLog
from sermon_crawler.app.summary import render_summary
from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.filters import (
    UnmatchedTerms,
    series_names,
    speaker_names,
    unmatched_terms,
)
from sermon_crawler.domain.naming import FilenameTooLong
from sermon_crawler.domain.sermon import Sermon
from sermon_crawler.storage.ledger import (
    SCHEMA_VERSION,
    Ledger,
    LedgerShapeUnexpected,
    LedgerTooNew,
    schema_version,
)
from sermon_crawler.storage.paths import LibraryPaths, run_stamp

logger = structlog.get_logger(__name__)


async def run_fetch(options: FetchOptions, deps: Deps, out: TextIO) -> ExitCode:
    """Run every step and return the exit code (spec section 6)."""
    paths = LibraryPaths(options.out_dir, options.church)
    lock = LibraryLock(paths.lock, deps.pid_alive, started=deps.process_started)
    try:
        took_over = lock.acquire()
    except LibraryLocked as exc:
        holder = "another process" if exc.pid is None else f"process {exc.pid}"
        print(f"The library {paths.root} is in use by {holder}.", file=out)
        return ExitCode.ABORTED
    try:
        stamp = run_stamp(deps.clock.now())
        log = RunLog(paths.run_dir(stamp), options.church.slug, deps.clock)
        ctx = RunContext(options=options, deps=deps, paths=paths, log=log, stamp=stamp, out=out)
        if took_over:
            log.warning(
                "start",
                "stale_lock",
                "took over a lock left by a process that is no longer running",
            )
        _remove_stale_parts(ctx)
        try:
            early = await _run_steps(ctx)
        except asyncio.CancelledError:
            ctx.say(_interrupted_line(ctx))
            _print_summary(ctx)
            raise
        except Exception as exc:
            _record_crash(ctx, exc)  # the run's audit trail, before the caller reports it
            raise
        if early is ExitCode.USAGE:
            return early
        _print_summary(ctx)
        if early is not None:
            return early
        return ExitCode.ERRORS if log.error_count else ExitCode.OK
    finally:
        lock.release()


def _ledger_usable(ctx: RunContext) -> bool:
    """Migrate an older ``state.db`` now, and refuse a newer one before any network call (E54).

    A library with no ``state.db`` yet is left alone, so a dry run still creates none. A dry
    run only reads the schema version: it never upgrades the file, since an upgrade is
    permanent and a dry run promises to change nothing.
    """
    if not ctx.paths.ledger.exists():
        return True
    try:
        if ctx.options.dry_run:
            if (version := schema_version(ctx.paths.ledger)) > SCHEMA_VERSION:
                raise LedgerTooNew(version)
        else:
            with Ledger(ctx.paths.ledger):
                pass
        return True
    except LedgerTooNew as exc:
        ctx.say(
            f"{ctx.paths.ledger} was written by a newer sermon-crawler (schema version "
            f"{exc.version}). Upgrade sermon-crawler to use this library."
        )
        return False
    except LedgerShapeUnexpected as exc:
        ctx.say(str(exc))
        return False


async def _run_steps(ctx: RunContext) -> ExitCode | None:
    if not _ledger_usable(ctx):
        return ExitCode.USAGE
    sermons = await load_catalog_for_run(ctx)
    if sermons is None:
        ctx.say("Could not load the sermon catalog; see the error log.")
        return ExitCode.ABORTED
    unmatched = unmatched_terms(ctx.options.sermon_filter, sermons)
    if unmatched:
        _report_unmatched(ctx, unmatched, sermons)
        return ExitCode.USAGE
    matched = [sermon for sermon in sermons if ctx.options.sermon_filter.matches(sermon)]
    ctx.counters.matched = len(matched)
    _report_matches(ctx, matched)
    if ctx.options.dry_run:
        for sermon in matched:
            ctx.say(_dry_run_line(ctx, sermon))
        return None
    resolutions = await resolve_all(ctx, matched)
    # Archiving runs on its own queue (spec step 6): alongside the download step, or after
    # the synchronous index step, which holds the event loop until the CSV is written.
    # A TaskGroup cancels the other step if one is cancelled (Ctrl+C) or crashes.
    if ctx.options.archive:
        require_wayback(ctx)  # before any step starts, so it cannot cancel a download
    try:
        async with asyncio.TaskGroup() as steps:
            if ctx.options.archive:
                steps.create_task(archive_step(ctx, matched, resolutions))
            if ctx.options.index:
                index_step(ctx, matched, resolutions)
            elif not ctx.options.archive_only:
                steps.create_task(download_step(ctx, matched, resolutions))
    except ExceptionGroup as group:
        # TaskGroup wraps every crash; hand the caller the original when there is only one.
        crash = sole_crash(group)
        if crash is group:
            raise
        raise crash from None
    return None


def _interrupted_line(ctx: RunContext) -> str:
    """What Ctrl+C left behind, which depends on which steps had begun."""
    left: list[str] = []
    if ctx.downloads_started:
        left.append("partial downloads were removed")
    if ctx.archive_started:
        left.append("captures not yet confirmed are checked again by the next run")
    if not left:
        return "Interrupted."
    return f"Interrupted; {', and '.join(left)}."


def _record_crash(ctx: RunContext, exc: Exception) -> None:
    """Log what crashed a step, and print the summary so far; never mask the crash itself."""
    for crash in crashes_of(exc):
        try:
            ctx.log.unexpected("run", crash)
        except OSError as failure:  # the log is what failed (a full disk); keep logging the rest
            logger.warning("run.crash_not_logged", crash=type(crash).__name__, error=str(failure))
    try:
        _print_summary(ctx)
    except OSError as failure:  # a broken stdout must not replace the crash being reported
        logger.warning("run.summary_not_printed", error=str(failure))


def _remove_stale_parts(ctx: RunContext) -> None:
    if not ctx.paths.church_dir.is_dir():
        return
    for part in sorted(ctx.paths.church_dir.glob("*.part")):
        part.unlink(missing_ok=True)
        ctx.log.warning(
            "start", "stale_part_removed", f"deleted {part.name}, left by an interrupted run"
        )


def _report_unmatched(
    ctx: RunContext, unmatched: UnmatchedTerms, sermons: Sequence[Sermon]
) -> None:
    for term in unmatched.speakers:
        ctx.say(f"No speaker matches {term!r}.")
    if unmatched.speakers:
        ctx.say("Speakers: " + ", ".join(speaker_names(sermons)))
    for term in unmatched.series:
        ctx.say(f"No series matches {term!r}.")
    if unmatched.series:
        ctx.say("Series: " + ", ".join(series_names(sermons)))


def _report_matches(ctx: RunContext, matched: Sequence[Sermon]) -> None:
    ctx.say(f"Matched {len(matched)} sermons.")
    if matched:
        ctx.say("Series: " + ", ".join(series_names(matched)))
        ctx.say("Speakers: " + ", ".join(speaker_names(matched)))


def _dry_run_line(ctx: RunContext, sermon: Sermon) -> str:
    try:
        # the format is known only once bytes arrive
        return ctx.filename_for(sermon, AudioFormat.MP3).name
    except FilenameTooLong:
        return f"(path too long) {sermon.title}"


def _print_summary(ctx: RunContext) -> None:
    lines = render_summary(
        ctx.counters,
        ctx.log,
        ctx.index_written,
        capture_slots=ctx.capture_slots,
        archive_capped=ctx.archive_capped,
    )
    for line in lines:
        ctx.say(line)
