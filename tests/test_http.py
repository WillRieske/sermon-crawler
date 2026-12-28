from datetime import UTC, datetime

import httpx
import pytest

from sermon_crawler.config import MAX_RETRY_DELAY_SECONDS
from sermon_crawler.http import is_transient_status, request_with_retry, retry_delay
from tests.fakes import FakeClock

URL = "https://example.test/page"


def scripted(items: list[httpx.Response | Exception]) -> tuple[httpx.AsyncClient, list[str]]:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        item = items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


async def test_transient_statuses_are_retried_with_backoff() -> None:
    client, seen = scripted([httpx.Response(503), httpx.Response(502), httpx.Response(200)])
    clock = FakeClock()
    async with client:
        response = await request_with_retry(client, "GET", URL, clock=clock)
    assert response.status_code == 200
    assert len(seen) == 3
    assert clock.sleeps == [2.0, 4.0]


async def test_retry_after_seconds_are_honored() -> None:
    client, _ = scripted([httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200)])
    clock = FakeClock()
    async with client:
        await request_with_retry(client, "GET", URL, clock=clock)
    assert clock.sleeps == [7.0]


async def test_retry_after_http_date_is_honored() -> None:
    later = "Thu, 01 Oct 2026 12:00:30 GMT"  # FakeClock starts at 12:00:00 UTC
    client, _ = scripted([httpx.Response(503, headers={"Retry-After": later}), httpx.Response(200)])
    clock = FakeClock()
    async with client:
        await request_with_retry(client, "GET", URL, clock=clock)
    assert clock.sleeps == [30.0]


async def test_a_numeric_retry_after_above_the_cap_sleeps_exactly_the_cap() -> None:
    too_long = str(int(MAX_RETRY_DELAY_SECONDS) * 10)
    client, _ = scripted(
        [httpx.Response(429, headers={"Retry-After": too_long}), httpx.Response(200)]
    )
    clock = FakeClock()
    async with client:
        await request_with_retry(client, "GET", URL, clock=clock)
    assert clock.sleeps == [MAX_RETRY_DELAY_SECONDS]


async def test_an_unparseable_retry_after_falls_back_to_normal_backoff() -> None:
    client, _ = scripted(
        [
            httpx.Response(503, headers={"Retry-After": "soon"}),
            httpx.Response(503, headers={"Retry-After": "not a date"}),
            httpx.Response(200),
        ]
    )
    clock = FakeClock()
    async with client:
        await request_with_retry(client, "GET", URL, clock=clock)
    assert clock.sleeps == [2.0, 4.0]


async def test_404_fails_on_the_first_attempt() -> None:
    client, seen = scripted([httpx.Response(404)])
    clock = FakeClock()
    async with client:
        with pytest.raises(httpx.HTTPStatusError):
            await request_with_retry(client, "GET", URL, clock=clock)
    assert len(seen) == 1
    assert clock.sleeps == []


async def test_gives_up_after_three_attempts() -> None:
    client, seen = scripted([httpx.Response(500)] * 3)
    async with client:
        with pytest.raises(httpx.HTTPStatusError):
            await request_with_retry(client, "GET", URL, clock=FakeClock())
    assert len(seen) == 3


async def test_connection_errors_are_retried_then_raised() -> None:
    client, seen = scripted([httpx.ConnectError("refused")] * 3)
    async with client:
        with pytest.raises(httpx.ConnectError):
            await request_with_retry(client, "GET", URL, clock=FakeClock())
    assert len(seen) == 3


async def test_connection_error_then_success() -> None:
    client, _ = scripted([httpx.ConnectError("refused"), httpx.Response(200)])
    async with client:
        response = await request_with_retry(client, "GET", URL, clock=FakeClock())
    assert response.status_code == 200


@pytest.mark.parametrize(
    ("status", "transient"),
    [(429, True), (500, True), (503, True), (404, False), (403, False), (200, False)],
)
def test_is_transient_status(status: int, transient: bool) -> None:
    assert is_transient_status(status) is transient


def test_retry_delay_falls_back_to_backoff_for_unparseable_headers() -> None:
    now = datetime(2026, 10, 1, tzinfo=UTC)
    assert [retry_delay(n, None, now) for n in (1, 2, 3)] == [2.0, 4.0, 8.0]
    assert retry_delay(2, "soon", now) == 4.0
    assert retry_delay(1, "999999999", now) == MAX_RETRY_DELAY_SECONDS


def test_retry_after_http_date_is_capped() -> None:
    now = datetime(2026, 10, 1, 12, 0, 0, tzinfo=UTC)
    delay = retry_delay(1, "Fri, 01 Oct 2100 12:00:00 GMT", now)
    assert delay == MAX_RETRY_DELAY_SECONDS


def test_retry_after_non_ascii_numeral_falls_back_to_backoff() -> None:
    now = datetime(2026, 10, 1, 12, 0, 0, tzinfo=UTC)
    assert retry_delay(2, "²", now, base=2.0) == 4.0


def test_retry_after_garbage_falls_back_to_backoff() -> None:
    now = datetime(2026, 10, 1, 12, 0, 0, tzinfo=UTC)
    assert retry_delay(1, "soon", now, base=2.0) == 2.0


@pytest.mark.parametrize(
    "failure",
    [httpx.ReadTimeout("no reply"), httpx.ReadError("reset"), httpx.WriteTimeout("slow")],
)
async def test_a_request_that_is_not_idempotent_is_not_resent_after_it_may_have_been_delivered(
    failure: Exception,
) -> None:
    client, seen = scripted([failure, httpx.Response(200)])
    async with client:
        with pytest.raises(type(failure)):
            await request_with_retry(client, "POST", URL, clock=FakeClock(), idempotent=False)
    assert len(seen) == 1


@pytest.mark.parametrize("failure", [httpx.ConnectError("refused"), httpx.ConnectTimeout("slow")])
async def test_a_request_that_is_not_idempotent_is_resent_when_it_never_reached_the_server(
    failure: Exception,
) -> None:
    client, seen = scripted([failure, httpx.Response(200)])
    async with client:
        response = await request_with_retry(
            client, "POST", URL, clock=FakeClock(), idempotent=False
        )
    assert response.status_code == 200
    assert len(seen) == 2


async def test_a_request_that_is_not_idempotent_is_not_resent_after_a_5xx() -> None:
    client, seen = scripted([httpx.Response(503), httpx.Response(200)])
    async with client:
        with pytest.raises(httpx.HTTPStatusError):
            await request_with_retry(client, "POST", URL, clock=FakeClock(), idempotent=False)
    assert len(seen) == 1


async def test_a_request_that_is_not_idempotent_is_resent_after_a_429() -> None:
    """A 429 says the server declined the request, so resending cannot duplicate it."""
    client, seen = scripted([httpx.Response(429), httpx.Response(200)])
    async with client:
        response = await request_with_retry(
            client, "POST", URL, clock=FakeClock(), idempotent=False
        )
    assert response.status_code == 200
    assert len(seen) == 2


async def test_the_default_is_to_retry_everything_transient() -> None:
    client, seen = scripted([httpx.ReadTimeout("no reply"), httpx.Response(200)])
    async with client:
        response = await request_with_retry(client, "GET", URL, clock=FakeClock())
    assert response.status_code == 200
    assert len(seen) == 2
