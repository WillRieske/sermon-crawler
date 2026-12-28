"""Streaming mp3 downloads (spec section 5, step 4; section 7)."""

from __future__ import annotations

import contextlib
import errno
from pathlib import Path
from typing import BinaryIO

import httpx
import structlog

from sermon_crawler.clock import Clock
from sermon_crawler.config import CHUNK_BYTES, RETRY_ATTEMPTS
from sermon_crawler.http import is_transient_status, retry_delay

log = structlog.get_logger(__name__)

# binary/octet-stream is what S3 serves for objects uploaded without a type.
ACCEPTED_TYPES = ("audio/", "application/octet-stream", "binary/octet-stream")
_WINDOWS_DISK_FULL = frozenset({39, 112})  # ERROR_HANDLE_DISK_FULL, ERROR_DISK_FULL


class DownloadRejected(Exception):
    """The response was not the complete audio file it claimed to be (spec E16)."""


class DiskFull(Exception):
    """The disk filled up mid-download (spec E21)."""


class _TransientStatus(Exception):
    def __init__(self, error: httpx.HTTPStatusError, retry_after: str | None) -> None:
        super().__init__(str(error))
        self.error = error
        self.retry_after = retry_after


def is_disk_full(exc: OSError) -> bool:
    return exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in _WINDOWS_DISK_FULL


def _open_part(part: Path) -> BinaryIO:
    return part.open("wb")


def _discard(part: Path) -> None:
    """Remove ``part``; a failing cleanup must not mask the error being handled."""
    with contextlib.suppress(OSError):
        part.unlink(missing_ok=True)


async def _attempt(
    client: httpx.AsyncClient,
    url: str,
    part: Path,
    chunk_bytes: int,
) -> int:
    async with client.stream("GET", url) as response:
        if is_transient_status(response.status_code):
            error = httpx.HTTPStatusError(
                f"HTTP {response.status_code} from {url}",
                request=response.request,
                response=response,
            )
            raise _TransientStatus(error, response.headers.get("Retry-After"))
        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if not content_type.startswith(ACCEPTED_TYPES):
            msg = f"expected audio from {url}, got Content-Type {content_type or 'none'!r}"
            raise DownloadRejected(msg)
        expected = response.headers.get("Content-Length")
        encoded = "Content-Encoding" in response.headers
        received = 0
        with _open_part(part) as handle:
            async for chunk in response.aiter_bytes(chunk_bytes):
                handle.write(chunk)
                received += len(chunk)
    if expected is not None and not encoded and received != int(expected):
        msg = f"received {received} of {expected} bytes from {url}"
        raise DownloadRejected(msg)
    log.info("download.complete", url=url, bytes=received)
    return received


async def download(
    client: httpx.AsyncClient,
    url: str,
    part: Path,
    *,
    clock: Clock,
    attempts: int = RETRY_ATTEMPTS,
    chunk_bytes: int = CHUNK_BYTES,
) -> int:
    """Stream ``url`` into ``part`` and return the byte count.

    ``part`` never survives an exception, cancellation included, so a failed or
    interrupted download leaves nothing behind and the next run starts clean.
    """
    try:
        attempt = 1
        while True:
            try:
                return await _attempt(client, url, part, chunk_bytes)
            except (_TransientStatus, httpx.TransportError) as exc:
                if attempt >= attempts:
                    if isinstance(exc, _TransientStatus):
                        raise exc.error from None
                    raise
                retry_after = exc.retry_after if isinstance(exc, _TransientStatus) else None
                delay = retry_delay(attempt, retry_after, clock.now())
                log.warning("download.retry", url=url, attempt=attempt, delay=delay)
                await clock.sleep(delay)
                attempt += 1
    except OSError as exc:
        _discard(part)
        if is_disk_full(exc):
            raise DiskFull(str(exc)) from exc
        raise
    except BaseException:
        _discard(part)
        raise
