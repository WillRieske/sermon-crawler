"""The Wayback Machine: CDX lookups, raw snapshots, and Save Page Now 2 (spec section 5, step 6).

Endpoints and reply shapes follow the SPN2 public API doc (spec section 5.4).
"""

from __future__ import annotations

from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, field_validator

from sermon_crawler.archive.credentials import IaKeys
from sermon_crawler.clock import Clock
from sermon_crawler.http import request_with_retry

WEB = "https://web.archive.org"
CDX_URL = f"{WEB}/cdx/search/cdx"
SAVE_URL = f"{WEB}/save"
STATUS_URL = f"{WEB}/save/status"
# Only 2xx and 3xx captures count as a snapshot of the URL.
CDX_STATUS_FILTER = "statuscode:[23].."
# SPN2 replies in JSON only when asked to.
_JSON = {"Accept": "application/json"}


class CdxUnreadable(ValueError):
    """CDX answered, but not with CDX records (spec E24)."""


class SpnRefused(Exception):
    """Save Page Now answered a submission with an error status (spec E25, E27, E33-E35)."""

    def __init__(self, status_ext: str, message: str) -> None:
        super().__init__(f"{status_ext}: {message}" if message else status_ext)
        self.status_ext = status_ext
        self.message = message


class SubmitReply(BaseModel):
    """What ``POST /save`` returns on success; ``_refusal`` reads an error status first."""

    job_id: str | None = None


class JobStatus(BaseModel):
    """What ``/save/status/<job_id>`` returns."""

    status: Literal["pending", "success", "error"]
    status_ext: str | None = None
    timestamp: str | None = None
    message: str = ""

    @field_validator("message", mode="before")
    @classmethod
    def _null_message_is_empty(cls, value: object) -> object:
        """SPN2 may send ``"message": null``; read it as no message."""
        return "" if value is None else value


class UserStatus(BaseModel):
    """What ``/save/status/user`` returns."""

    available: int
    processing: int


class WaybackApi(Protocol):
    """The Wayback Machine calls the archive step makes; tests substitute a fake."""

    @property
    def authenticated(self) -> bool:
        """True when submissions carry Internet Archive keys."""
        ...

    async def newest_snapshot(self, url: str) -> str | None:
        """The newest 2xx/3xx snapshot's timestamp, or None; raises if CDX fails (E24)."""
        ...

    async def fetch_snapshot(self, url: str, timestamp: str) -> str:
        """The page as captured at ``timestamp``; raises if it cannot be fetched (E29)."""
        ...

    async def available_slots(self) -> int:
        """Free capture sessions on the account (keys only)."""
        ...

    async def submit(self, url: str, *, force_get: bool) -> str | None:
        """Ask for a capture; the job id with keys, None when anonymous."""
        ...

    async def job_status(self, job_id: str) -> JobStatus:
        """The state of a submitted capture job."""
        ...


def is_wayback_timestamp(value: object) -> bool:
    """True for a Wayback timestamp: exactly 14 ASCII decimal digits (``YYYYMMDDhhmmss``)."""
    return isinstance(value, str) and len(value) == 14 and value.isascii() and value.isdecimal()


def parse_newest_snapshot(text: str) -> str | None:
    """The timestamp of the last CDX record in ``text``, or None if there is none."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    fields = lines[-1].split()
    timestamp = fields[1] if len(fields) > 1 else ""
    if not is_wayback_timestamp(timestamp):
        msg = f"not a CDX record: {lines[-1][:200]!r}"
        raise CdxUnreadable(msg)
    return timestamp


def snapshot_url(url: str, timestamp: str) -> str:
    """The raw (``id_``) replay URL: the page as captured, without Wayback's link rewriting."""
    return f"{WEB}/web/{timestamp}id_/{url}"


def _refusal(response: httpx.Response) -> SpnRefused | None:
    """The SPN2 error in a reply body, if the body carries one.

    A body with a ``status_ext`` is a refusal in any reply. A 2xx body that says
    ``"status": "error"`` without one is too (``error:unknown``): SPN2 accepted the request
    but did not queue it. A failed reply without a ``status_ext`` is left to its HTTP status.
    """
    try:
        body: Any = response.json()
    except ValueError:  # not JSON (an HTML page, an empty body)
        return None
    if not isinstance(body, dict):
        return None
    status_ext = body.get("status_ext")
    if not isinstance(status_ext, str):
        if not (response.is_success and body.get("status") == "error"):
            return None
        status_ext = "error:unknown"
    message = body.get("message")
    return SpnRefused(status_ext, message if isinstance(message, str) else "")


class Wayback:
    """The real Wayback Machine, reached through its own client (keys never leave it)."""

    def __init__(self, client: httpx.AsyncClient, clock: Clock, keys: IaKeys | None) -> None:
        self._client = client
        self._clock = clock
        self._keys = keys

    @property
    def authenticated(self) -> bool:
        """True when submissions carry Internet Archive keys."""
        return self._keys is not None

    def _headers(self) -> dict[str, str]:
        """JSON-accepting headers for SPN2 calls; ``Authorization`` is added only with keys.

        The keys are sent here per request, never set on the shared client, so they cannot reach
        the CDX or snapshot requests.
        """
        if self._keys is None:
            return dict(_JSON)
        return {**_JSON, "Authorization": self._keys.authorization()}

    async def newest_snapshot(self, url: str) -> str | None:
        """The newest 2xx/3xx snapshot's timestamp, or None; raises if CDX fails (E24)."""
        response = await request_with_retry(
            self._client,
            "GET",
            CDX_URL,
            clock=self._clock,
            params={"url": url, "filter": CDX_STATUS_FILTER, "limit": "-1"},
        )
        return parse_newest_snapshot(response.text)

    async def fetch_snapshot(self, url: str, timestamp: str) -> str:
        """The page as captured at ``timestamp``; raises if it cannot be fetched (E29)."""
        response = await request_with_retry(
            self._client, "GET", snapshot_url(url, timestamp), clock=self._clock
        )
        return response.text

    async def available_slots(self) -> int:
        """Free capture sessions on the account (keys only)."""
        if self._keys is None:
            msg = "the user status needs Internet Archive keys"
            raise RuntimeError(msg)
        stamp = str(int(self._clock.now().timestamp() * 1000))  # defeats a cached reply
        response = await request_with_retry(
            self._client,
            "GET",
            f"{STATUS_URL}/user",
            clock=self._clock,
            params={"_t": stamp},
            headers=self._headers(),
        )
        return UserStatus.model_validate(response.json()).available

    async def submit(self, url: str, *, force_get: bool) -> str | None:
        """Ask SPN2 to capture ``url``; return the job id, or None when anonymous.

        Raises SpnRefused when SPN2 answers with an error status, whether in a 2xx body or
        in a failed response's body (decision 3), httpx.HTTPStatusError for any other failed
        response, and ValueError when a keyed 2xx reply is not JSON.
        """
        fields = {"url": url, "skip_first_archive": "1"}
        if force_get:
            fields["force_get"] = "1"  # a plain file: skip SPN2's HEAD-then-browser logic
        try:
            response = await request_with_retry(
                self._client,
                "POST",
                SAVE_URL,
                clock=self._clock,
                data=fields,
                headers=self._headers(),
                idempotent=False,  # a lost reply must not become a second capture job
            )
        except httpx.HTTPStatusError as exc:
            refusal = _refusal(exc.response)
            if refusal is not None:
                raise refusal from exc
            raise
        refusal = _refusal(response)
        if refusal is not None:
            raise refusal
        if self._keys is None:
            return None  # anonymous: accepted, but there is no job to poll
        reply = SubmitReply.model_validate(response.json())
        if reply.job_id is None:
            raise SpnRefused("error:unknown", "SPN2 accepted the request but returned no job id")
        return reply.job_id

    async def job_status(self, job_id: str) -> JobStatus:
        """The state of a submitted capture job."""
        response = await request_with_retry(
            self._client,
            "GET",
            f"{STATUS_URL}/{job_id}",
            clock=self._clock,
            headers=self._headers(),
        )
        return JobStatus.model_validate(response.json())
