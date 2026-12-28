"""Step 6: save series pages, sermon pages, and mp3s to the Wayback Machine (spec section 5)."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

import httpx

from sermon_crawler.app.context import Resolution, RunContext
from sermon_crawler.app.crashes import crashes_of
from sermon_crawler.archive.capture import CaptureOutcome, Capturer, CaptureResult, SubmitGate
from sermon_crawler.archive.freshness import Freshness, compare_listings
from sermon_crawler.archive.wayback import WaybackApi
from sermon_crawler.config import ARCHIVE_CONCURRENCY
from sermon_crawler.domain.sermon import Series, Sermon, SermonKey
from sermon_crawler.storage.ledger import ArchiveStatus, Ledger

STAGE = "archive"

# What a read of the live site or of Wayback raises when the page cannot be read: transport and
# HTTP failures (every request goes through ``request_with_retry``, which raises only these) and
# unreadable content (``CdxUnreadable`` is a ``ValueError``). Anything else is a bug, and falls
# through to ``_guarded``'s E32 handler.
_UNREADABLE = (httpx.HTTPError, ValueError)


class Kind(Enum):
    """What an archived URL is. Archived kind by kind in this order (spec section 5, step 6)."""

    SERIES = "series"
    PAGE = "page"
    AUDIO = "audio"


@dataclass(frozen=True)
class ArchiveJob:
    """One URL to archive; ``sermon_id`` labels its log entries, ``series`` its listing."""

    kind: Kind
    url: str
    sermon_id: str | None
    series: Series | None = None


def plan_jobs(
    sermons: Sequence[Sermon], resolutions: Mapping[SermonKey, Resolution]
) -> list[ArchiveJob]:
    """Every URL the run archives, each once: series pages, sermon pages, then mp3s.

    Pages go before audio so a daily bandwidth cap (E27) defers only audio, never the small pages.
    """
    jobs: list[ArchiveJob] = []
    seen: set[str] = set()

    def add(job: ArchiveJob) -> None:
        if job.url not in seen:
            seen.add(job.url)
            jobs.append(job)

    for sermon in sermons:
        if sermon.series is not None:  # a sermon with no series has no series page
            add(ArchiveJob(Kind.SERIES, sermon.series.url, None, sermon.series))
    for sermon in sermons:
        add(ArchiveJob(Kind.PAGE, sermon.page_url, sermon.id))
    for sermon in sermons:
        resolution = resolutions[sermon.key]
        if resolution.status == "ok" and resolution.audio_url is not None:
            add(ArchiveJob(Kind.AUDIO, resolution.audio_url, sermon.id))
    return jobs


async def archive_step(
    ctx: RunContext, sermons: Sequence[Sermon], resolutions: Mapping[SermonKey, Resolution]
) -> None:
    """Archive every planned URL; failures are logged, never raised.

    The step opens its own ledger connection. It runs alongside the download step in the
    same thread, and every ledger write is one committed statement with no ``await``
    inside it, so the two connections never hold conflicting locks.
    """
    wayback = require_wayback(ctx)
    try:
        jobs = plan_jobs(sermons, resolutions)
        if jobs:
            ctx.archive_started = True
            gate = SubmitGate(wayback, ctx.deps.clock)
            capturer = Capturer(wayback, ctx.deps.clock, gate)
            with Ledger(ctx.paths.ledger) as ledger:
                await _Archiver(ctx, wayback, ledger, gate, capturer).run(jobs)
    except Exception as exc:  # E32: a setup failure must not cancel the download step
        for crash in crashes_of(exc):  # a TaskGroup wraps what escaped a worker
            ctx.log.unexpected(STAGE, crash)
    if wayback.authenticated:
        try:
            ctx.capture_slots = await wayback.available_slots()
        except _UNREADABLE:
            ctx.capture_slots = None  # the summary leaves the line out
        except Exception as exc:  # E32
            ctx.capture_slots = None
            ctx.log.unexpected(STAGE, exc)


def require_wayback(ctx: RunContext) -> WaybackApi:
    """The run's Wayback client; a missing one is a programming error, raised up front.

    ``run_fetch`` calls this before any step starts, so the error cannot cancel a download.
    """
    if ctx.deps.wayback is None:
        msg = "archiving needs Deps.wayback"
        raise ValueError(msg)
    return ctx.deps.wayback


class _Archiver:
    """Works through the queue with ``ARCHIVE_CONCURRENCY`` workers."""

    def __init__(
        self,
        ctx: RunContext,
        wayback: WaybackApi,
        ledger: Ledger,
        gate: SubmitGate,
        capturer: Capturer,
    ) -> None:
        self.ctx = ctx
        self.wayback = wayback
        self.ledger = ledger
        self.gate = gate
        self.capturer = capturer
        self.capped = False

    async def run(self, jobs: Sequence[ArchiveJob]) -> None:
        """Archive each ``Kind`` in turn, finishing one kind before the next starts.

        Queue order alone cannot order submissions: a job with more awaits before the
        gate (a series page reads its live listing first) loses the race to a job taken
        after it. Draining kind by kind makes the spec's order structural, at the cost of
        idle workers while a kind's last captures finish.
        """
        queues = {kind: deque(job for job in jobs if job.kind is kind) for kind in Kind}

        async def worker(queue: deque[ArchiveJob]) -> None:
            while queue and not self.capped:
                await self._guarded(queue.popleft())

        try:
            for queue in queues.values():
                # A TaskGroup, not gather: if a worker's own error handler fails (a full disk
                # under the run log), the siblings are cancelled before the ledger closes.
                async with asyncio.TaskGroup() as workers:
                    for _ in range(ARCHIVE_CONCURRENCY):
                        workers.create_task(worker(queue))
        finally:
            # Never started (the cap was hit, or a failed worker stopped the run): next run.
            self.ctx.counters.archive_deferred += sum(len(queue) for queue in queues.values())

    async def _guarded(self, job: ArchiveJob) -> None:
        try:
            await self._archive(job)
        except Exception as exc:  # E32
            self.ctx.log.unexpected(STAGE, exc, sermon_id=job.sermon_id, url=job.url)

    async def _archive(self, job: ArchiveJob) -> None:
        if job.kind is Kind.SERIES:
            await self._series(job)  # re-checked every run, whatever the ledger says
            return
        previous = self.ledger.archive_record(job.url)
        if previous is not None and previous.status == "archived":
            self.ctx.counters.already_archived += 1
            return
        try:
            timestamp = await self.wayback.newest_snapshot(job.url)
        except _UNREADABLE as exc:
            self._cdx_failed(job, exc)
            return
        if timestamp is not None:
            self._record(job, "archived", timestamp)
            self.ctx.counters.already_archived += 1
            return
        await self._capture(job)

    async def _capture(self, job: ArchiveJob) -> None:
        self._apply(job, await self.capturer.capture(job.url, force_get=job.kind is Kind.AUDIO))

    async def _series(self, job: ArchiveJob) -> None:
        """Save a series page only when its newest snapshot is missing or out of date."""
        if job.series is None:
            msg = f"series job without a series: {job.url}"
            raise ValueError(msg)
        source = self.ctx.deps.source
        try:
            live = await source.series_listing(job.series)
        except _UNREADABLE as exc:
            message = f"the live series page could not be read ({type(exc).__name__}: {exc})"
            self._error(job, "series_listing_failed", f"{message}; not saved")
            return
        if not live:  # E28
            self._error(
                job,
                "series_listing_empty",
                "the live series page lists no sermons, so its markup has probably changed; "
                "not saved",
            )
            return
        try:
            timestamp = await self.wayback.newest_snapshot(job.url)
        except _UNREADABLE as exc:
            self._cdx_failed(job, exc)
            return
        if timestamp is not None:
            try:
                snapshot = await self.wayback.fetch_snapshot(job.url, timestamp)
            except _UNREADABLE as exc:  # E29
                message = f"snapshot {timestamp} could not be fetched ({type(exc).__name__})"
                self._error(job, "snapshot_unavailable", f"{message}; not saved")
                return
            freshness = compare_listings(live, source.parse_series_listing(snapshot))
            if freshness is Freshness.FRESH:
                self._record(job, "archived", timestamp)
                self.ctx.counters.series_fresh += 1
                return
            if freshness is Freshness.UNPARSEABLE:  # E30
                self._warning(
                    job,
                    "snapshot_unparseable",
                    f"snapshot {timestamp} lists no sermons; saving the page again",
                )
        await self._capture(job)

    def _cdx_failed(self, job: ArchiveJob, exc: Exception) -> None:
        # E24: submitting blind could create the duplicate capture this check prevents.
        message = f"the CDX lookup failed ({type(exc).__name__}: {exc}); not submitted"
        self._error(job, "cdx_failed", message)

    def _apply(self, job: ArchiveJob, result: CaptureResult) -> None:
        detail = result.detail
        match result.outcome:
            case CaptureOutcome.ARCHIVED:
                self._record(job, "archived", result.timestamp)
                self._saved(job, confirmed=True)
            case CaptureOutcome.SUBMITTED:
                self._record(job, "submitted", None)
                self._saved(job, confirmed=False)
            case CaptureOutcome.PENDING:  # E26
                self._record(job, "submitted", None)
                self._saved(job, confirmed=False)
                self._warning(job, "capture_pending", f"{detail}; the next run re-checks it")
            case CaptureOutcome.STATUS_UNKNOWN:
                self._record(job, "submitted", None)
                self._saved(job, confirmed=False)
                self._error(
                    job,
                    "capture_status_unknown",
                    f"submitted, but its status could not be read ({detail}); "
                    "the next run re-checks it",
                )
            case CaptureOutcome.FAILED:  # E25
                self._record(job, "failed", None)
                self._error(job, "capture_failed", detail)
            case CaptureOutcome.TARGET_RATE_LIMITED:  # E34
                self._record(job, "failed", None)
                self._error(job, "target_rate_limited", detail)
            case CaptureOutcome.URL_DAILY_CAP:  # E35
                self._record(job, "failed", None)
                self._warning(
                    job,
                    "url_capture_cap",
                    f"{detail}; the next run's CDX check finds today's captures",
                )
            case CaptureOutcome.DAILY_CAP:  # E27
                self._daily_cap(job, detail)

    def _saved(self, job: ArchiveJob, *, confirmed: bool) -> None:
        if job.kind is Kind.SERIES:
            self.ctx.counters.series_resaved += 1
        elif confirmed:
            self.ctx.counters.archived += 1
        else:
            self.ctx.counters.archive_submitted += 1

    def _daily_cap(self, job: ArchiveJob, detail: str) -> None:
        """Stop archiving for this run; log the cap once (E27, decision 8)."""
        self.ctx.counters.archive_deferred += 1
        if self.capped:
            return
        self.capped = True
        self.ctx.archive_capped = True
        self.gate.close()
        self._error(
            job, "daily_cap", f"{detail}; archiving stops for this run and resumes on the next"
        )

    def _record(self, job: ArchiveJob, status: ArchiveStatus, timestamp: str | None) -> None:
        self.ledger.record_archive(
            job.url,
            status=status,
            snapshot_timestamp=timestamp,
            checked_at=self.ctx.deps.clock.now(),
        )

    def _error(self, job: ArchiveJob, kind: str, message: str) -> None:
        self.ctx.log.error(STAGE, kind, message, sermon_id=job.sermon_id, url=job.url)

    def _warning(self, job: ArchiveJob, kind: str, message: str) -> None:
        self.ctx.log.warning(STAGE, kind, message, sermon_id=job.sermon_id, url=job.url)
