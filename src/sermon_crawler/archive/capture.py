"""One URL from Save Page Now submission to verdict (spec section 5, step 6, and 5.4)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Literal

import httpx
import structlog

from sermon_crawler.archive.wayback import SpnRefused, WaybackApi, is_wayback_timestamp
from sermon_crawler.clock import Clock
from sermon_crawler.config import (
    CAPTURE_PENDING_TIMEOUT,
    CAPTURE_POLL_SECONDS,
    RETRY_ATTEMPTS,
    SESSION_LIMIT_MAX_RESUBMITS,
    SLOT_WAIT_SECONDS,
    SUBMITS_PER_MINUTE_ANONYMOUS,
    SUBMITS_PER_MINUTE_WITH_KEYS,
    TARGET_RATE_LIMIT_WAIT_SECONDS,
)

log = structlog.get_logger(__name__)

# Daily caps: nothing more can be captured today (spec E27).
DAILY_CAP_ERRORS = frozenset(
    {
        "error:max-daily-bandwidth",
        "error:max-daily-bandwidth-from-ip",
        "error:max-daily-bandwidth-host",
    }
)
SESSION_LIMIT = "error:user-session-limit"  # E33
TARGET_RATE_LIMITED = "error:too-many-requests"  # E34: the target host limits Wayback
URL_DAILY_CAP = "error:too-many-daily-captures"  # E35
# pydantic's ValidationError is a ValueError, so this also covers malformed replies.
_API_ERRORS = (httpx.HTTPError, ValueError)
#: A submission that failed this way may still have reached SPN2 and started a job.
_MAYBE_ACCEPTED = (
    httpx.ReadTimeout,
    httpx.ReadError,
    httpx.RemoteProtocolError,
    httpx.WriteTimeout,
    httpx.WriteError,
)

_Resubmit = Literal["session_limit", "target_rate_limited"]


def _describe(exc: Exception) -> str:
    """What to record about a failed call: its type, and its text unless that could hold a secret.

    A transport error's text can quote the request: h11 refuses a malformed header with the whole
    value in the message, and ``Authorization`` carries the IA secret. Only its type is kept.
    """
    if isinstance(exc, httpx.TransportError | UnicodeError):  # a UnicodeError quotes the character
        return type(exc).__name__
    return f"{type(exc).__name__}: {exc}"


class CaptureOutcome(StrEnum):
    """How one capture ended, as the archive step sees it."""

    ARCHIVED = "archived"  # the job succeeded
    SUBMITTED = "submitted"  # anonymous: accepted, never confirmed
    PENDING = "pending"  # still running 15 minutes after submission (E26)
    STATUS_UNKNOWN = "status_unknown"  # submitted, but its status could not be read
    FAILED = "failed"  # the job or the submission failed (E25)
    TARGET_RATE_LIMITED = "target_rate_limited"  # E34, after the last attempt
    URL_DAILY_CAP = "url_daily_cap"  # E35
    DAILY_CAP = "daily_cap"  # E27: stop archiving for this run


@dataclass(frozen=True)
class CaptureResult:
    """A capture's outcome, its snapshot timestamp when known, and detail for the logs."""

    outcome: CaptureOutcome
    timestamp: str | None = None
    detail: str = ""


class GateClosed(Exception):
    """A daily cap closed the gate: nothing more is submitted this run (decision 8)."""


class SubmitGate:
    """Lets one submission through at a time, spaced to the per-minute rate (spec 5.4).

    With keys, each turn also waits until the account reports a free capture slot (E33). That
    is a check at submission time, not a count of the jobs this run has running: SPN2 itself
    refuses a submission that has no free slot, which ``Capturer`` handles. The first turn's
    slot check is the spec's start-of-run read of the user status. The other half of
    ``min(3, available)``, three jobs at once, is the caller's: the archive step runs
    ``ARCHIVE_CONCURRENCY`` workers.
    """

    def __init__(self, wayback: WaybackApi, clock: Clock) -> None:
        per_minute = (
            SUBMITS_PER_MINUTE_WITH_KEYS if wayback.authenticated else SUBMITS_PER_MINUTE_ANONYMOUS
        )
        self.interval = timedelta(minutes=1) / per_minute
        self._wayback = wayback
        self._clock = clock
        self._lock = asyncio.Lock()
        self._next: float | None = None  # monotonic: a wall-clock step cannot stall the gate
        self._closed = False

    def close(self) -> None:
        """Refuse every later turn: after a daily cap nothing more can be captured today."""
        self._closed = True

    @asynccontextmanager
    async def turn(self) -> AsyncIterator[None]:
        """Wait for this submission's turn; the next one starts ``interval`` after it ends."""
        async with self._lock:
            if self._closed:
                raise GateClosed
            if self._next is not None:
                wait = self._next - self._clock.monotonic()
                if wait > 0:
                    await self._clock.sleep(wait)
            if self._wayback.authenticated:
                await self._wait_for_slot()
            if self._closed:
                raise GateClosed
            try:
                yield
            finally:
                self._next = self._clock.monotonic() + self.interval.total_seconds()

    async def _wait_for_slot(self) -> None:
        while not self._closed:  # a daily cap while waiting ends the wait; turn() raises
            try:
                available = await self._wayback.available_slots()
            except _API_ERRORS as exc:
                # Not fatal: SPN2 itself refuses a submission that has no free slot (E33).
                log.warning("wayback.user_status_failed", error=type(exc).__name__)
                return
            if available > 0:
                return
            log.info("wayback.waiting_for_slot", seconds=SLOT_WAIT_SECONDS)  # E33
            await self._clock.sleep(SLOT_WAIT_SECONDS)


class Capturer:
    """Captures one URL: submit through the gate, then poll the job until it ends."""

    def __init__(self, wayback: WaybackApi, clock: Clock, gate: SubmitGate) -> None:
        self._wayback = wayback
        self._clock = clock
        self._gate = gate

    async def capture(self, url: str, *, force_get: bool) -> CaptureResult:
        """Capture ``url``. Never raises for a Wayback-side failure."""
        attempt = 1
        session_refusals = 0
        while True:
            result = await self._attempt(url, force_get=force_get)
            if isinstance(result, CaptureResult):
                return result
            if result == "session_limit":
                session_refusals += 1
                if session_refusals > SESSION_LIMIT_MAX_RESUBMITS:  # E33, bounded
                    detail = f"{SESSION_LIMIT} on {session_refusals} submissions; giving up"
                    return CaptureResult(CaptureOutcome.FAILED, detail=detail)
                log.info("wayback.session_limit", url=url)  # E33: wait for a slot; no failure
                continue
            if attempt >= RETRY_ATTEMPTS:  # E34, out of attempts
                detail = f"{TARGET_RATE_LIMITED} on all {attempt} attempts"
                return CaptureResult(CaptureOutcome.TARGET_RATE_LIMITED, detail=detail)
            attempt += 1
            log.info("wayback.target_rate_limited", url=url, wait=TARGET_RATE_LIMIT_WAIT_SECONDS)
            await self._clock.sleep(TARGET_RATE_LIMIT_WAIT_SECONDS)

    async def _attempt(self, url: str, *, force_get: bool) -> CaptureResult | _Resubmit:
        try:
            async with self._gate.turn():
                job_id = await self._wayback.submit(url, force_get=force_get)
        except GateClosed:
            return CaptureResult(CaptureOutcome.DAILY_CAP, detail="archiving stopped for today")
        except SpnRefused as exc:
            return _classify(exc.status_ext, exc.message)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 429:  # from SPN2 itself, after retries: an account-level cap (E27)
                return CaptureResult(CaptureOutcome.DAILY_CAP, detail="HTTP 429 from Save Page Now")
            return CaptureResult(
                CaptureOutcome.FAILED, detail=f"Save Page Now answered HTTP {status}"
            )
        except _API_ERRORS as exc:
            detail = _describe(exc)
            if isinstance(exc, _MAYBE_ACCEPTED):
                detail += " (the request may have been accepted; the next run's CDX check finds it)"
            return CaptureResult(CaptureOutcome.FAILED, detail=detail)
        if job_id is None:
            return CaptureResult(CaptureOutcome.SUBMITTED)
        return await self._await_job(job_id)

    async def _await_job(self, job_id: str) -> CaptureResult | _Resubmit:
        deadline = self._clock.monotonic() + CAPTURE_PENDING_TIMEOUT.total_seconds()
        while True:
            try:
                status = await self._wayback.job_status(job_id)
            except _API_ERRORS as exc:
                return CaptureResult(CaptureOutcome.STATUS_UNKNOWN, detail=_describe(exc))
            if status.status == "success":
                # Nothing to record without a valid timestamp: re-check next run.
                if not is_wayback_timestamp(status.timestamp):
                    got = "none" if status.timestamp is None else repr(status.timestamp[:40])
                    detail = (
                        f"job {job_id} succeeded but reported no valid snapshot timestamp "
                        f"(got {got})"
                    )
                    return CaptureResult(CaptureOutcome.STATUS_UNKNOWN, detail=detail)
                return CaptureResult(CaptureOutcome.ARCHIVED, timestamp=status.timestamp)
            if status.status == "error":
                return _classify(status.status_ext or "", status.message)
            if self._clock.monotonic() >= deadline:
                detail = f"job {job_id} still pending after {CAPTURE_PENDING_TIMEOUT}"
                return CaptureResult(CaptureOutcome.PENDING, detail=detail)
            await self._clock.sleep(CAPTURE_POLL_SECONDS)


def _classify(status_ext: str, message: str) -> CaptureResult | _Resubmit:
    """Map an SPN2 error status to what the run does about it (spec E25, E27, E33-E35)."""
    detail = ": ".join(part for part in (status_ext, message) if part)
    if status_ext in DAILY_CAP_ERRORS:
        return CaptureResult(CaptureOutcome.DAILY_CAP, detail=detail)
    if status_ext == SESSION_LIMIT:
        return "session_limit"
    if status_ext == TARGET_RATE_LIMITED:
        return "target_rate_limited"
    if status_ext == URL_DAILY_CAP:
        return CaptureResult(CaptureOutcome.URL_DAILY_CAP, detail=detail)
    return CaptureResult(CaptureOutcome.FAILED, detail=detail or "Save Page Now reported an error")
