import re

import sermon_crawler
from sermon_crawler.clock import SystemClock
from tests.fakes import FakeClock


def test_version_is_semver() -> None:
    # The value itself is checked against the release tag in CI (the version-tag job).
    assert re.fullmatch(r"\d+\.\d+\.\d+", sermon_crawler.__version__)


async def test_system_clock_is_timezone_aware() -> None:
    clock = SystemClock()
    assert clock.now().tzinfo is not None
    await clock.sleep(0)


async def test_fake_clock_advances_only_when_slept_on() -> None:
    clock = FakeClock()
    start = clock.now()
    await clock.sleep(2.5)
    assert clock.sleeps == [2.5]
    assert (clock.now() - start).total_seconds() == 2.5
