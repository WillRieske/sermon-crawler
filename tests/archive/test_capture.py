import asyncio
from datetime import timedelta
from itertools import pairwise

import httpx
import pytest

from sermon_crawler.archive.capture import (
    DAILY_CAP_ERRORS,
    CaptureOutcome,
    Capturer,
    GateClosed,
    SubmitGate,
)
from sermon_crawler.archive.wayback import JobStatus
from sermon_crawler.config import (
    CAPTURE_PENDING_TIMEOUT,
    CAPTURE_POLL_SECONDS,
    SESSION_LIMIT_MAX_RESUBMITS,
    SLOT_WAIT_SECONDS,
    TARGET_RATE_LIMIT_WAIT_SECONDS,
)
from tests.fakes import LEAKY_TRANSPORT_MESSAGE, FakeClock, FakeWayback

PAGE = "https://grace.example.org/sermons/example-sermon-thirty-six/"


def capturer(wayback: FakeWayback) -> Capturer:
    return Capturer(wayback, wayback.clock, SubmitGate(wayback, wayback.clock))


@pytest.fixture
def wayback() -> FakeWayback:
    return FakeWayback(FakeClock())


async def test_a_successful_job_is_archived_with_its_timestamp(wayback: FakeWayback) -> None:
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.ARCHIVED
    assert result.timestamp == wayback.clock.now().strftime("%Y%m%d%H%M%S")
    assert wayback.submissions == [(PAGE, False, wayback.clock.now())]


async def test_force_get_reaches_the_submission(wayback: FakeWayback) -> None:
    await capturer(wayback).capture("https://cdn.example/1.mp3", force_get=True)
    assert wayback.submissions[0][1] is True


async def test_an_anonymous_capture_is_submitted_unconfirmed() -> None:
    wayback = FakeWayback(FakeClock(), authenticated=False)
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.SUBMITTED


async def test_a_job_pending_for_fifteen_minutes_is_left_pending(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "pending")
    start = wayback.clock.now()
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.PENDING
    elapsed = wayback.clock.now() - start
    # Not a poll longer than the spec's 15 minutes: the worker holds one of three slots.
    assert (
        CAPTURE_PENDING_TIMEOUT
        <= elapsed
        < CAPTURE_PENDING_TIMEOUT + timedelta(seconds=CAPTURE_POLL_SECONDS)
    )
    assert set(wayback.clock.sleeps) == {CAPTURE_POLL_SECONDS}


async def test_a_failed_status_check_leaves_the_capture_unconfirmed(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "status-fails")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.STATUS_UNKNOWN
    assert "ReadTimeout" in result.detail


async def test_a_job_error_is_a_failure(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "error:invalid-host-resolution")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.FAILED
    assert "error:invalid-host-resolution" in result.detail


@pytest.mark.parametrize("status_ext", sorted(DAILY_CAP_ERRORS))
@pytest.mark.parametrize("prefix", ["", "refused:"])
async def test_every_bandwidth_cap_is_a_daily_cap(
    wayback: FakeWayback, status_ext: str, prefix: str
) -> None:
    wayback.script(PAGE, prefix + status_ext)  # "": the job ends in it; "refused:": refused
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.DAILY_CAP


async def test_http_429_from_save_page_now_is_a_daily_cap(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "http:429")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.DAILY_CAP


async def test_any_other_http_failure_is_a_failure(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "http:502")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.FAILED
    assert "502" in result.detail


async def test_a_session_limit_waits_for_a_free_slot_and_resubmits(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "refused:error:user-session-limit", "success")
    wayback.slots = [5, 0, 0, 3]  # free, then full twice, then free again
    gate = SubmitGate(wayback, wayback.clock)
    result = await Capturer(wayback, wayback.clock, gate).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.ARCHIVED
    assert len(wayback.submissions) == 2
    interval = gate.interval.total_seconds()
    assert wayback.clock.sleeps == [interval, SLOT_WAIT_SECONDS, SLOT_WAIT_SECONDS]


async def test_target_rate_limiting_waits_and_resubmits(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "error:too-many-requests", "success")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.ARCHIVED
    assert wayback.clock.sleeps.count(TARGET_RATE_LIMIT_WAIT_SECONDS) == 1


async def test_target_rate_limiting_fails_after_the_last_attempt(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "error:too-many-requests")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.TARGET_RATE_LIMITED
    assert len(wayback.submissions) == 3
    assert wayback.clock.sleeps.count(TARGET_RATE_LIMIT_WAIT_SECONDS) == 2


async def test_a_session_limit_does_not_spend_the_target_rate_limit_attempts(
    wayback: FakeWayback,
) -> None:
    """E33 refusals are free: two of them, then two E34 refusals, still leave a 3rd attempt."""
    wayback.script(
        PAGE,
        "refused:error:user-session-limit",
        "refused:error:user-session-limit",
        "error:too-many-requests",
        "error:too-many-requests",
        "success",
    )
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.ARCHIVED
    assert len(wayback.submissions) == 5


async def test_a_url_captured_too_often_today_is_a_url_cap(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "error:too-many-daily-captures")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.URL_DAILY_CAP


@pytest.mark.parametrize(("authenticated", "seconds"), [(True, 10.0), (False, 30.0)])
async def test_submissions_are_spaced_to_the_per_minute_rate(
    authenticated: bool, seconds: float
) -> None:
    wayback = FakeWayback(FakeClock(), authenticated=authenticated)
    capture = capturer(wayback)
    for n in range(3):
        await capture.capture(f"{PAGE}{n}", force_get=False)
    times = [at for _, _, at in wayback.submissions]
    assert [b - a for a, b in pairwise(times)] == [timedelta(seconds=seconds)] * 2


async def test_concurrent_captures_never_submit_faster_than_the_rate(
    wayback: FakeWayback,
) -> None:
    capture = capturer(wayback)
    await asyncio.gather(*(capture.capture(f"{PAGE}{n}", force_get=False) for n in range(6)))
    times = sorted(at for _, _, at in wayback.submissions)
    assert all(b - a >= timedelta(seconds=10) for a, b in pairwise(times))


async def test_the_gate_waits_while_no_slot_is_free(wayback: FakeWayback) -> None:
    wayback.slots = [0, 0, 2]
    await capturer(wayback).capture(PAGE, force_get=False)
    assert wayback.clock.sleeps[:2] == [SLOT_WAIT_SECONDS, SLOT_WAIT_SECONDS]


async def test_anonymous_submissions_never_ask_for_slots() -> None:
    wayback = FakeWayback(FakeClock(), authenticated=False)
    wayback.slots_error = AssertionError("anonymous users have no user status")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.SUBMITTED


async def test_a_failed_user_status_does_not_block_the_submission(wayback: FakeWayback) -> None:
    wayback.slots_error = httpx.ReadTimeout("user status timed out")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.ARCHIVED


async def test_a_closed_gate_refuses_every_later_turn(wayback: FakeWayback) -> None:
    gate = SubmitGate(wayback, wayback.clock)
    gate.close()
    with pytest.raises(GateClosed):
        async with gate.turn():
            pass
    result = await Capturer(wayback, wayback.clock, gate).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.DAILY_CAP
    assert wayback.submissions == []


async def test_closing_the_gate_releases_a_turn_waiting_for_a_slot(wayback: FakeWayback) -> None:
    wayback.slots = [0]  # the account never frees a slot
    gate = SubmitGate(wayback, wayback.clock)
    capture = asyncio.create_task(
        Capturer(wayback, wayback.clock, gate).capture(PAGE, force_get=False)
    )

    async def polling_for_a_slot() -> None:
        while SLOT_WAIT_SECONDS not in wayback.clock.sleeps:
            await asyncio.sleep(0)

    await asyncio.wait_for(polling_for_a_slot(), timeout=5)  # bounded: fails, never hangs
    gate.close()
    result = await asyncio.wait_for(capture, timeout=5)  # without the fix it polls forever
    assert result.outcome is CaptureOutcome.DAILY_CAP
    assert wayback.submissions == []


async def test_a_session_limit_that_never_clears_ends_as_a_failure(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "refused:error:user-session-limit")  # the last step repeats
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.FAILED
    assert "error:user-session-limit" in result.detail
    assert "giving up" in result.detail
    assert len(wayback.submissions) == SESSION_LIMIT_MAX_RESUBMITS + 1


async def test_a_job_that_succeeds_without_a_timestamp_is_status_unknown(
    wayback: FakeWayback,
) -> None:
    wayback.script(PAGE, "success-no-timestamp")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.STATUS_UNKNOWN
    assert result.timestamp is None
    assert "no valid snapshot timestamp" in result.detail


@pytest.mark.parametrize("timestamp", ["null", "2026", "   ", "2026100112050x", "٢٠٢٦١٠٠١١٢٠٥٠٢"])
async def test_a_job_that_succeeds_with_an_unusable_timestamp_is_status_unknown(
    wayback: FakeWayback, timestamp: str
) -> None:
    """Only 14 ASCII digits are a Wayback timestamp; 'archived' is final, so none may slip in."""
    wayback.script(PAGE, f"success-timestamp:{timestamp}")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.STATUS_UNKNOWN
    assert result.timestamp is None
    assert "no valid snapshot timestamp" in result.detail


async def test_a_transport_error_is_recorded_by_type_never_by_text(wayback: FakeWayback) -> None:
    """h11 quotes a malformed Authorization header in full; that text must not be recorded."""
    wayback.script(PAGE, "transport-fails")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.FAILED
    assert result.detail == "LocalProtocolError"
    assert LEAKY_TRANSPORT_MESSAGE not in result.detail


async def test_a_submission_that_may_have_been_accepted_says_so(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "read-timeout")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.FAILED
    assert result.detail.startswith("ReadTimeout (the request may have been accepted")
    assert wayback.submitted_urls() == [PAGE]


async def test_a_unicode_error_is_recorded_by_type_never_by_text(wayback: FakeWayback) -> None:
    """httpx raises UnicodeEncodeError for a non-ASCII header, quoting the character."""
    wayback.script(PAGE, "unicode-fails")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.FAILED
    assert result.detail == "UnicodeEncodeError"


async def test_a_job_status_transport_error_is_recorded_by_type_never_by_text(
    wayback: FakeWayback,
) -> None:
    wayback.script(PAGE, "status-leaks")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.STATUS_UNKNOWN
    assert "LocalProtocolError" in result.detail
    assert "TOPSECRET" not in result.detail


async def test_a_wall_clock_step_backwards_does_not_stall_the_gate(wayback: FakeWayback) -> None:
    """An NTP correction or a resume from sleep moves now(); the gate paces on monotonic time."""
    capture = capturer(wayback)
    await capture.capture(f"{PAGE}1", force_get=False)
    wayback.clock.current -= timedelta(hours=1)
    sleeps_before = len(wayback.clock.sleeps)
    await capture.capture(f"{PAGE}2", force_get=False)
    first_sleep = wayback.clock.sleeps[sleeps_before]
    # Paced by the interval, neither stalled for the hour nor skipped.
    interval = SubmitGate(wayback, wayback.clock).interval.total_seconds()
    assert first_sleep == pytest.approx(interval)


async def test_a_wall_clock_step_backwards_does_not_stretch_the_pending_wait(
    wayback: FakeWayback, monkeypatch: pytest.MonkeyPatch
) -> None:
    wayback.script(PAGE, "pending")
    original_job_status = wayback.job_status

    async def stepping_back(job_id: str) -> JobStatus:
        wayback.clock.current -= timedelta(minutes=30)  # the wall clock keeps stepping back
        return await original_job_status(job_id)

    monkeypatch.setattr(wayback, "job_status", stepping_back)
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.PENDING
    polls = sum(1 for seconds in wayback.clock.sleeps if seconds == CAPTURE_POLL_SECONDS)
    assert polls * CAPTURE_POLL_SECONDS <= CAPTURE_PENDING_TIMEOUT.total_seconds()


async def test_a_malformed_submit_reply_is_a_failure(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "malformed")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.FAILED
    assert result.detail == "ValueError: the reply was not JSON"


async def test_a_job_error_without_a_status_ext_keeps_its_message_only(
    wayback: FakeWayback,
) -> None:
    wayback.script(PAGE, "bare-error")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.FAILED
    assert result.detail == "the job fell over"  # no leading ": "


async def test_a_job_error_with_nothing_at_all_still_says_what_happened() -> None:
    wayback = FakeWayback(FakeClock())
    wayback.script(PAGE, "empty-error")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.FAILED
    assert result.detail == "Save Page Now reported an error"


async def test_a_turn_queued_behind_another_is_refused_when_the_gate_closes(
    wayback: FakeWayback,
) -> None:
    gate = SubmitGate(wayback, wayback.clock)
    release = asyncio.Event()
    holding = asyncio.Event()

    async def first() -> None:
        async with gate.turn():
            holding.set()
            await release.wait()

    async def second() -> None:
        async with gate.turn():
            pytest.fail("a closed gate must not let a queued turn submit")

    first_task = asyncio.create_task(first())
    await asyncio.wait_for(holding.wait(), timeout=5)
    second_task = asyncio.create_task(second())  # queues on the gate's lock
    await asyncio.sleep(0)
    gate.close()
    release.set()
    await asyncio.wait_for(first_task, timeout=5)
    with pytest.raises(GateClosed):
        await asyncio.wait_for(second_task, timeout=5)
