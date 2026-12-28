"""HTTP requests with the spec's retry rules (spec section 6)."""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
import structlog

from sermon_crawler.clock import Clock
from sermon_crawler.config import MAX_RETRY_DELAY_SECONDS, RETRY_ATTEMPTS, RETRY_BASE_SECONDS

log = structlog.get_logger(__name__)


#: Failures that guarantee the server never saw the request, so resending cannot duplicate it.
_NEVER_DELIVERED = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


def is_transient_status(status: int) -> bool:
    """HTTP 429 and every 5xx are worth retrying; every other status fails at once."""
    return status == 429 or status >= 500


def retry_delay(
    attempt: int, retry_after: str | None, now: datetime, base: float = RETRY_BASE_SECONDS
) -> float:
    """Seconds to wait after failed ``attempt`` (1-based), honoring ``Retry-After``."""
    if retry_after:
        value = retry_after.strip()
        if value.isascii() and value.isdecimal():
            return min(float(value), MAX_RETRY_DELAY_SECONDS)
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            pass
        else:
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            return min(max(0.0, (when - now).total_seconds()), MAX_RETRY_DELAY_SECONDS)
    return base * float(2 ** (attempt - 1))


async def request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    clock: Clock,
    attempts: int = RETRY_ATTEMPTS,
    idempotent: bool = True,
    **kwargs: Any,
) -> httpx.Response:
    """Send a request, retrying transient failures; raise ``httpx.HTTPError`` otherwise.

    A request that is not ``idempotent`` (one that creates something, like a capture job) is
    resent only when the server cannot have acted on it: a connection that never opened, or an
    explicit 429. A read timeout or a 5xx may follow work the server did, so those raise and the
    caller finds out what happened by looking, not by asking again.
    """
    for attempt in range(1, attempts + 1):
        try:
            response = await client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            if attempt == attempts or not (idempotent or isinstance(exc, _NEVER_DELIVERED)):
                raise
            delay = retry_delay(attempt, None, clock.now())
            log.warning(
                "http.retry", url=url, attempt=attempt, error=type(exc).__name__, delay=delay
            )
            await clock.sleep(delay)
            continue
        retryable = idempotent or response.status_code == 429
        if is_transient_status(response.status_code) and retryable and attempt < attempts:
            delay = retry_delay(attempt, response.headers.get("Retry-After"), clock.now())
            log.warning(
                "http.retry", url=url, attempt=attempt, status=response.status_code, delay=delay
            )
            await clock.sleep(delay)
            continue
        log.debug("http.response", method=method, url=url, status=response.status_code)
        response.raise_for_status()
        return response
    msg = "unreachable: the last attempt either returns or raises"
    raise AssertionError(msg)
