import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from structlog.testing import capture_logs

from sermon_crawler.archive.credentials import IaKeys
from sermon_crawler.archive.wayback import (
    CDX_STATUS_FILTER,
    CDX_URL,
    SAVE_URL,
    STATUS_URL,
    CdxUnreadable,
    SpnRefused,
    Wayback,
    parse_newest_snapshot,
    snapshot_url,
)
from tests.fakes import START, FakeClock

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "wayback"
SECRET = "s3cr3t-value"
KEYS = IaKeys("acc355", SECRET)
PAGE = "https://grace.example.org/sermons/example-sermon-thirty-six/"
JOB = "00000000-0000-4000-8000-000000000001"

Handler = Callable[[httpx.Request], httpx.Response]


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str) -> httpx.Response:
    return httpx.Response(200, json=json.loads(fixture(name)))


@asynccontextmanager
async def wayback(
    handler: Handler, keys: IaKeys | None = KEYS
) -> AsyncIterator[tuple[Wayback, list[httpx.Request]]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(record)) as client:
        yield Wayback(client, FakeClock(), keys), seen


def form(request: httpx.Request) -> dict[str, list[str]]:
    return parse_qs(request.content.decode())


async def test_cdx_lookup_asks_for_the_newest_2xx_or_3xx_capture() -> None:
    async with wayback(lambda _: httpx.Response(200, text=fixture("cdx_hit.txt"))) as (api, seen):
        assert await api.newest_snapshot(PAGE) == "20250929120000"
    [request] = seen
    assert str(request.url).split("?")[0] == CDX_URL
    assert dict(request.url.params) == {"url": PAGE, "filter": CDX_STATUS_FILTER, "limit": "-1"}


async def test_an_empty_cdx_reply_means_no_snapshot() -> None:
    async with wayback(lambda _: httpx.Response(200, text=fixture("cdx_miss.txt"))) as (api, _):
        assert await api.newest_snapshot(PAGE) is None


@pytest.mark.parametrize("body", ["<html>Too many requests</html>", "only-one-field\n"])
def test_a_cdx_reply_that_is_not_cdx_records_is_unreadable(body: str) -> None:
    with pytest.raises(CdxUnreadable):
        parse_newest_snapshot(body)


def test_the_newest_snapshot_is_the_last_record() -> None:
    older = "com,x)/ 20200101000000 https://x/ text/html 200 AAA 1\n"
    assert parse_newest_snapshot(older + fixture("cdx_hit.txt")) == "20250929120000"


async def test_a_failed_cdx_lookup_raises() -> None:
    async with wayback(lambda _: httpx.Response(404)) as (api, _):
        with pytest.raises(httpx.HTTPStatusError):
            await api.newest_snapshot(PAGE)


async def test_a_snapshot_is_fetched_raw() -> None:
    async with wayback(lambda _: httpx.Response(200, text="<html>then</html>")) as (api, seen):
        assert await api.fetch_snapshot(PAGE, "20250929120000") == "<html>then</html>"
    assert str(seen[0].url) == snapshot_url(PAGE, "20250929120000")
    assert snapshot_url(PAGE, "20250929120000") == (
        f"https://web.archive.org/web/20250929120000id_/{PAGE}"
    )


async def test_submit_with_keys_posts_the_form_and_returns_the_job_id() -> None:
    async with wayback(lambda _: fixture_json("submit_job.json")) as (api, seen):
        assert await api.submit(PAGE, force_get=False) == JOB
    [request] = seen
    assert (request.method, str(request.url)) == ("POST", SAVE_URL)
    assert request.headers["Authorization"] == f"LOW acc355:{SECRET}"
    assert request.headers["Accept"] == "application/json"
    assert form(request) == {"url": [PAGE], "skip_first_archive": ["1"]}


async def test_submit_asks_for_a_plain_get_for_audio() -> None:
    async with wayback(lambda _: fixture_json("submit_job.json")) as (api, seen):
        await api.submit("https://cdn.example/1.mp3", force_get=True)
    assert form(seen[0])["force_get"] == ["1"]


async def test_an_anonymous_submit_sends_no_keys_and_returns_no_job() -> None:
    saving = httpx.Response(200, text="<html>Saving</html>")
    async with wayback(lambda _: saving, keys=None) as (api, seen):
        assert await api.submit(PAGE, force_get=False) is None
    assert "Authorization" not in seen[0].headers


async def test_a_refusal_in_a_2xx_reply_raises_spn_refused() -> None:
    async with wayback(lambda _: fixture_json("submit_refused.json")) as (api, _):
        with pytest.raises(SpnRefused) as refused:
            await api.submit(PAGE, force_get=False)
    assert refused.value.status_ext == "error:user-session-limit"


async def test_a_refusal_in_a_failed_reply_raises_spn_refused() -> None:
    body = {"status": "error", "status_ext": "error:max-daily-bandwidth", "message": "5GB"}
    async with wayback(lambda _: httpx.Response(400, json=body)) as (api, _):
        with pytest.raises(SpnRefused) as refused:
            await api.submit(PAGE, force_get=False)
    assert refused.value.status_ext == "error:max-daily-bandwidth"


async def test_a_429_without_a_status_is_retried_then_raised() -> None:
    async with wayback(lambda _: httpx.Response(429, text="slow down")) as (api, seen):
        with pytest.raises(httpx.HTTPStatusError) as failure:
            await api.submit(PAGE, force_get=False)
    assert failure.value.response.status_code == 429
    assert len(seen) == 3  # the M1 retry policy: three attempts


async def test_a_keyed_reply_that_is_not_json_raises_value_error() -> None:
    saving = httpx.Response(200, text="<html>Saving</html>")
    async with wayback(lambda _: saving) as (api, _):
        with pytest.raises(ValueError):  # Capturer records it as FAILED
            await api.submit(PAGE, force_get=False)


async def test_a_reply_without_a_job_id_is_refused() -> None:
    async with wayback(lambda _: httpx.Response(200, json={"url": PAGE})) as (api, _):
        with pytest.raises(SpnRefused, match="no job id"):
            await api.submit(PAGE, force_get=False)


@pytest.mark.parametrize(
    ("name", "status", "status_ext", "timestamp"),
    [
        ("status_success.json", "success", None, "20261001130000"),
        ("status_pending.json", "pending", None, None),
        ("status_error.json", "error", "error:invalid-host-resolution", None),
    ],
)
async def test_job_status_reads_each_state(
    name: str, status: str, status_ext: str | None, timestamp: str | None
) -> None:
    async with wayback(lambda _: fixture_json(name)) as (api, seen):
        result = await api.job_status(JOB)
    assert (result.status, result.status_ext, result.timestamp) == (status, status_ext, timestamp)
    assert str(seen[0].url) == f"{STATUS_URL}/{JOB}"
    assert seen[0].headers["Authorization"] == f"LOW acc355:{SECRET}"


@pytest.mark.parametrize(
    ("name", "available"), [("user_status_free.json", 12), ("user_status_full.json", 0)]
)
async def test_user_status_reads_the_free_slots(name: str, available: int) -> None:
    async with wayback(lambda _: fixture_json(name)) as (api, seen):
        assert await api.available_slots() == available
    [request] = seen
    assert str(request.url).split("?")[0] == f"{STATUS_URL}/user"
    assert request.url.params["_t"] == str(int(START.timestamp() * 1000))  # cache buster
    assert request.headers["Authorization"] == f"LOW acc355:{SECRET}"


async def test_user_status_without_keys_is_a_programming_error() -> None:
    async with wayback(lambda _: fixture_json("user_status_free.json"), keys=None) as (api, _):
        with pytest.raises(RuntimeError):
            await api.available_slots()


async def test_the_secret_never_reaches_the_console_log() -> None:
    replies = iter([httpx.Response(429), fixture_json("submit_job.json")])
    async with wayback(lambda _: next(replies)) as (api, _):
        with capture_logs() as logs:
            await api.submit(PAGE, force_get=False)
    assert logs  # the retry was logged
    assert SECRET not in repr(logs)


async def test_job_status_without_keys_sends_no_authorization() -> None:
    async with wayback(lambda _: fixture_json("status_pending.json"), keys=None) as (api, seen):
        result = await api.job_status(JOB)
    assert result.status == "pending"
    assert "Authorization" not in seen[0].headers


async def test_job_status_reads_a_null_message_as_empty() -> None:
    body = {"status": "error", "status_ext": "error:proxy-error", "message": None}
    async with wayback(lambda _: httpx.Response(200, json=body)) as (api, _):
        result = await api.job_status(JOB)
    assert result.message == ""


@pytest.mark.parametrize(
    "body",
    [
        {"status": "queued"},  # a status outside pending/success/error
        ["pending"],  # not an object
        {},  # no status at all
    ],
)
async def test_job_status_rejects_an_unexpected_body(body: object) -> None:
    async with wayback(lambda _: httpx.Response(200, json=body)) as (api, _):
        with pytest.raises(ValueError):  # Capturer records it as STATUS_UNKNOWN
            await api.job_status(JOB)


@pytest.mark.parametrize(
    "status_ext",
    [
        "error:user-session-limit",
        "error:max-daily-bandwidth",
        "error:too-many-daily-captures",
        "error:too-many-requests",
    ],
)
async def test_an_anonymous_refusal_in_a_2xx_reply_raises_spn_refused(status_ext: str) -> None:
    """Anonymous callers are the ones certain to hit the caps, and have no job id to notice by."""
    reply = httpx.Response(200, json={"status": "error", "status_ext": status_ext})
    async with wayback(lambda _: reply, keys=None) as (api, _):
        with pytest.raises(SpnRefused) as refused:
            await api.submit(PAGE, force_get=False)
    assert refused.value.status_ext == status_ext


async def test_an_anonymous_refusal_from_the_recorded_reply_raises_spn_refused() -> None:
    async with wayback(lambda _: fixture_json("submit_refused.json"), keys=None) as (api, _):
        with pytest.raises(SpnRefused) as refused:
            await api.submit(PAGE, force_get=False)
    assert refused.value.status_ext == "error:user-session-limit"


@pytest.mark.parametrize("keys", [None, KEYS], ids=["anonymous", "keyed"])
async def test_a_2xx_error_without_a_status_ext_is_a_refusal_that_keeps_its_message(
    keys: IaKeys | None,
) -> None:
    body = {"status": "error", "message": "You cannot make more captures today"}
    async with wayback(lambda _: httpx.Response(200, json=body), keys=keys) as (api, _):
        with pytest.raises(SpnRefused) as refused:
            await api.submit(PAGE, force_get=False)
    assert refused.value.status_ext == "error:unknown"
    assert refused.value.message == "You cannot make more captures today"


async def test_a_failed_reply_with_an_error_status_but_no_status_ext_keeps_its_http_status() -> (
    None
):
    """A 429 here is the account-level cap (E27); it must not become a generic refusal."""
    body = {"status": "error", "message": "slow down"}
    async with wayback(lambda _: httpx.Response(429, json=body)) as (api, _):
        with pytest.raises(httpx.HTTPStatusError) as failure:
            await api.submit(PAGE, force_get=False)
    assert failure.value.response.status_code == 429


async def test_a_lost_reply_is_not_resubmitted() -> None:
    """SPN2 may have queued the job; a second POST would create a duplicate capture."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("the reply never came", request=request)

    async with wayback(handler) as (api, seen):
        with pytest.raises(httpx.ReadTimeout):
            await api.submit(PAGE, force_get=False)
    assert len(seen) == 1


async def test_a_5xx_submit_reply_is_not_resubmitted() -> None:
    async with wayback(lambda _: httpx.Response(503)) as (api, seen):
        with pytest.raises(httpx.HTTPStatusError):
            await api.submit(PAGE, force_get=False)
    assert len(seen) == 1


async def test_a_connection_that_never_opened_is_resubmitted() -> None:
    replies: list[httpx.Response | Exception] = [
        httpx.ConnectError("refused"),
        fixture_json("submit_job.json"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    async with wayback(handler) as (api, seen):
        assert await api.submit(PAGE, force_get=False) == JOB
    assert len(seen) == 2
