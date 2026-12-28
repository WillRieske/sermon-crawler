"""Test doubles shared across the suite."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx

from sermon_crawler.archive.wayback import SAVE_URL, JobStatus, SpnRefused
from sermon_crawler.domain.sermon import Series, Sermon
from sermon_crawler.issues import IssueLog
from sermon_crawler.sources.protocol import CatalogBuild, CatalogUnavailable
from tests.factories import CHURCH

START = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)


#: What h11 puts in the error for a malformed header: the whole value, ``Authorization`` included.
LEAKY_TRANSPORT_MESSAGE = "Illegal header value b'LOW acc:TOPSECRETVALUE'"


class FakeClock:
    """A clock that moves only when slept on, recording every sleep."""

    def __init__(self, start: datetime = START) -> None:
        self.current = start
        self.elapsed = (
            0.0  # the monotonic reading: only sleeping moves it, never a step of ``current``
        )
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.current

    def monotonic(self) -> float:
        return self.elapsed

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.current += timedelta(seconds=seconds)
        self.elapsed += seconds
        await asyncio.sleep(0)


@dataclass(frozen=True)
class Issue:
    level: str
    stage: str
    kind: str
    message: str
    sermon_id: str | None
    url: str | None


@dataclass
class RecordingIssueLog:
    """An IssueLog that keeps its entries in memory."""

    issues: list[Issue] = field(default_factory=list)

    def error(
        self,
        stage: str,
        kind: str,
        message: str,
        *,
        sermon_id: str | None = None,
        url: str | None = None,
        traceback: str | None = None,
    ) -> None:
        self.issues.append(Issue("error", stage, kind, message, sermon_id, url))

    def warning(
        self,
        stage: str,
        kind: str,
        message: str,
        *,
        sermon_id: str | None = None,
        url: str | None = None,
    ) -> None:
        self.issues.append(Issue("warning", stage, kind, message, sermon_id, url))

    def kinds(self, level: str) -> list[str]:
        return [issue.kind for issue in self.issues if issue.level == level]


# Not a playable mp3. ID3 tags can be written to any bytes, which is all the tests need.
MP3_BYTES = b"\xff\xfb\x90\x00" * 256


def audio_url_for(sermon_id: str) -> str:
    return f"https://cdn.example/{sermon_id}.mp3"


class FakeSource:
    """A SermonSource with a fixed catalog; audio defaults to audio_url_for(id)."""

    def __init__(
        self,
        sermons: Iterable[Sermon],
        *,
        audio: dict[str, str | BaseException] | None = None,
        complete: bool = True,
    ) -> None:
        self.church = CHURCH
        self.sermons = list(sermons)
        self.audio = dict(audio or {})
        self.complete = complete
        self.fail_catalog = False
        self.catalog_builds = 0
        self.resolved: list[str] = []
        self.listings: dict[str, frozenset[str] | BaseException] = {}
        self.listing_calls: list[str] = []

    async def build_catalog(self, log: IssueLog) -> CatalogBuild:
        self.catalog_builds += 1
        if self.fail_catalog:
            raise CatalogUnavailable("HTTPStatusError: 503 from the API")
        return CatalogBuild(tuple(self.sermons), self.complete)

    async def resolve_audio_url(self, sermon: Sermon) -> str:
        self.resolved.append(sermon.id)
        value = self.audio.get(sermon.id, audio_url_for(sermon.id))
        if isinstance(value, BaseException):
            raise value
        return value

    async def series_listing(self, series: Series) -> frozenset[str]:
        self.listing_calls.append(series.url)
        value = self.listings.get(series.url)
        if isinstance(value, BaseException):
            raise value
        if value is not None:
            return value
        return frozenset(
            s.page_url for s in self.sermons if s.series is not None and s.series.url == series.url
        )

    def parse_series_listing(self, html: str) -> frozenset[str]:
        """Fake snapshots list one sermon URL per line."""
        return frozenset(line.strip() for line in html.splitlines() if line.strip())


class Mp3Server:
    """Serves MP3_BYTES for any URL unless overridden, and records every request."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.overrides: dict[str, Callable[[], httpx.Response]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        if url in self.overrides:
            return self.overrides[url]()
        return httpx.Response(200, headers={"Content-Type": "audio/mpeg"}, content=MP3_BYTES)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


class FakeWayback:
    """A WaybackApi with scripted submissions; an unscripted URL is captured at once.

    ``script(url, *steps)`` sets what successive submissions of ``url`` do, the last step
    repeating. Steps:

    - ``"success"``: the job succeeds (and the URL gains a snapshot);
    - ``"pending"``: the job never finishes;
    - ``"status-fails"``: every job-status call raises;
    - ``"error:<...>"``: the job ends in that SPN2 error status, e.g. ``"error:not-found"``;
    - ``"refused:<status_ext>"``: the submission itself is refused with that status;
    - ``"http:<code>"``: the submission fails with that HTTP status after retries;
    - ``"hang"``: the submission never returns;
    - ``"malformed"``: the submission's reply cannot be read (a ``ValueError``);
    - ``"bare-error"``: the job ends in an error that carries no ``status_ext``, only a message;
    - ``"empty-error"``: the job ends in an error with neither ``status_ext`` nor a message;
    - ``"success-no-timestamp"``: the job succeeds but reports no snapshot timestamp;
    - ``"success-timestamp:<value>"``: the job succeeds and reports exactly ``<value>``;
    - ``"transport-fails"``: the submission raises a transport error whose text quotes a secret
      (``LEAKY_TRANSPORT_MESSAGE``), as h11 does for a malformed ``Authorization`` header;
    - ``"read-timeout"``: the submission times out awaiting the reply (it may have been accepted);
    - ``"unicode-fails"``: the submission raises a UnicodeEncodeError quoting its characters;
    - ``"status-leaks"``: every job-status call raises that same error.

    Anonymous fakes return no job id, as the real anonymous submit does.
    """

    def __init__(self, clock: FakeClock, *, authenticated: bool = True) -> None:
        self.clock = clock
        self._authenticated = authenticated
        self.snapshots: dict[str, str] = {}  # url -> newest snapshot timestamp
        self.snapshot_html: dict[str, str] = {}  # url -> that snapshot's HTML
        self.live_pages: dict[str, str] = {}  # url -> HTML a successful capture records
        self.cdx_errors: dict[str, Exception] = {}
        self.snapshot_errors: dict[str, Exception] = {}
        self.slots: list[int] = [5]  # successive available counts; the last repeats
        self.slots_error: Exception | None = None
        self.scripts: dict[str, list[str]] = {}
        self.cdx_lookups: list[str] = []
        self.submissions: list[tuple[str, bool, datetime]] = []  # url, force_get, when
        self._jobs: dict[str, tuple[str, str]] = {}  # job id -> (url, step)

    @property
    def authenticated(self) -> bool:
        return self._authenticated

    def script(self, url: str, *steps: str) -> None:
        self.scripts[url] = list(steps)

    def submitted_urls(self) -> list[str]:
        return [url for url, _, _ in self.submissions]

    async def newest_snapshot(self, url: str) -> str | None:
        self.cdx_lookups.append(url)
        await asyncio.sleep(0)
        if url in self.cdx_errors:
            raise self.cdx_errors[url]
        return self.snapshots.get(url)

    async def fetch_snapshot(self, url: str, timestamp: str) -> str:
        await asyncio.sleep(0)
        if url in self.snapshot_errors:
            raise self.snapshot_errors[url]
        return self.snapshot_html.get(url, "")

    async def available_slots(self) -> int:
        await asyncio.sleep(0)
        if self.slots_error is not None:
            raise self.slots_error
        return self.slots.pop(0) if len(self.slots) > 1 else self.slots[0]

    async def submit(self, url: str, *, force_get: bool) -> str | None:
        await asyncio.sleep(0)
        steps = self.scripts.get(url, ["success"])
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        self.submissions.append((url, force_get, self.clock.now()))
        if step == "hang":
            await asyncio.Event().wait()
        if step == "malformed":
            raise ValueError("the reply was not JSON")
        if step == "unicode-fails":
            "é☃".encode("ascii")  # raises UnicodeEncodeError quoting the characters
        if step == "read-timeout":
            raise httpx.ReadTimeout("no reply")
        if step == "transport-fails":
            raise httpx.LocalProtocolError(LEAKY_TRANSPORT_MESSAGE)
        if step.startswith("refused:"):
            raise SpnRefused(step.removeprefix("refused:"), "refused by the fake")
        if step.startswith("http:"):
            request = httpx.Request("POST", SAVE_URL)
            response = httpx.Response(int(step.removeprefix("http:")), request=request)
            raise httpx.HTTPStatusError(
                f"HTTP {response.status_code}", request=request, response=response
            )
        if not self._authenticated:
            return None
        job_id = f"job-{len(self.submissions)}"
        self._jobs[job_id] = (url, step)
        return job_id

    async def job_status(self, job_id: str) -> JobStatus:
        await asyncio.sleep(0)
        url, step = self._jobs[job_id]
        if step == "status-fails":
            raise httpx.ReadTimeout("status timed out")
        if step == "status-leaks":
            raise httpx.LocalProtocolError(LEAKY_TRANSPORT_MESSAGE)
        if step.startswith("success-timestamp:"):
            return JobStatus(status="success", timestamp=step.removeprefix("success-timestamp:"))
        if step == "pending":
            return JobStatus(status="pending")
        if step == "bare-error":
            return JobStatus(status="error", message="the job fell over")
        if step == "empty-error":
            return JobStatus(status="error")
        if step == "success-no-timestamp":
            return JobStatus(status="success")
        if step.startswith("error:"):
            return JobStatus(status="error", status_ext=step, message="failed in the fake")
        timestamp = self.clock.now().strftime("%Y%m%d%H%M%S")
        self.snapshots[url] = timestamp
        if url in self.live_pages:
            self.snapshot_html[url] = self.live_pages[url]
        return JobStatus(status="success", timestamp=timestamp)
