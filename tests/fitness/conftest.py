"""Fitness functions fail closed: a skipped or xfailed fitness test is a failed one.

A green run must mean the architecture and error-row checks actually executed and passed.
Without this, a stray ``skip``, ``skipif``, ``xfail``, module-level skip or ``importorskip``
would turn a broken boundary into a passing run. The one exception is a test marked
``local_config``: it reads the developer's own ``churches.toml``, which CI does not have
(extension spec section 8.2), so it may skip, but only with a reason that says that file is
missing.
"""

from collections.abc import Generator
from typing import Any

import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, Any, None]:
    outcome = yield
    report = outcome.get_result()
    if hasattr(report, "wasxfail"):
        report.outcome = "failed"
        report.longrepr = f"{item.nodeid}: fitness tests may not be xfail"
        return
    allowed = item.get_closest_marker("local_config") is not None and (
        "no churches.toml" in str(report.longrepr)
    )
    if report.skipped and not allowed:
        report.outcome = "failed"
        report.longrepr = f"{item.nodeid}: fitness tests may not be skipped"


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector: pytest.Collector) -> Generator[None, Any, None]:
    outcome = yield
    report = outcome.get_result()
    if report.skipped:
        report.outcome = "failed"
        report.longrepr = f"{collector.nodeid}: fitness modules may not be skipped"
