from collections.abc import Callable

import httpx
import pytest

from sermon_crawler.config import RETRY_ATTEMPTS
from sermon_crawler.sources.loud.detect import detect
from sermon_crawler.sources.loud.options import LoudOptions
from sermon_crawler.sources.protocol import Detection, Homepage, NotDetected
from tests.fakes import FakeClock

HOME = Homepage(url="https://www.grace.example.org/welcome/", html="<html></html>")
PROBE = "https://www.grace.example.org/wp-json/wp/v2/loud_sermon"
CHECK = "GET /wp-json/wp/v2/loud_sermon?per_page=1"

Respond = Callable[[httpx.Request], httpx.Response]


async def run_detect(respond: Respond) -> tuple[Detection | NotDetected, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return respond(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await detect(HOME, client, FakeClock())
    return result, seen


async def test_a_loud_site_is_detected_at_its_origin() -> None:
    result, seen = await run_detect(lambda request: httpx.Response(200, json=[{"id": 1}]))
    assert result == Detection(
        adapter="loud-wordpress", url="https://www.grace.example.org", options=LoudOptions()
    )
    [request] = seen
    assert str(request.url.copy_with(query=None)) == PROBE
    assert request.url.params["per_page"] == "1"


async def test_an_empty_sermon_list_still_counts() -> None:
    result, _ = await run_detect(lambda request: httpx.Response(200, json=[]))
    assert isinstance(result, Detection)


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (404, None, "answered HTTP 404"),
        (503, None, "answered HTTP 503"),
        (200, {"code": "rest_no_route"}, "did not answer with a JSON list"),
        (200, "<html>not json</html>", "did not answer with JSON"),
    ],
)
async def test_a_site_without_the_loud_endpoint_is_not_detected(
    status: int, body: object, reason: str
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    result, _ = await run_detect(respond)
    assert result == NotDetected("loud-wordpress", f"{CHECK} {reason}")


async def test_an_unreachable_site_is_not_detected_after_the_usual_retries() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    result, seen = await run_detect(refuse)
    assert result == NotDetected("loud-wordpress", f"{CHECK} failed (ConnectError)")
    assert len(seen) == RETRY_ATTEMPTS
