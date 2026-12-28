"""Fixtures shared by the whole suite."""

from collections.abc import Iterator

import pytest
import structlog


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """`main` points structlog at stderr; undo that so a captured stream is not kept open."""
    yield
    structlog.reset_defaults()
