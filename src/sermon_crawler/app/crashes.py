"""Reading the exception groups a ``TaskGroup`` raises."""

from __future__ import annotations


def crashes_of(exc: Exception) -> list[Exception]:
    """The exceptions behind ``exc``: itself, or every leaf of a (nested) exception group."""
    if isinstance(exc, ExceptionGroup):
        return [leaf for member in exc.exceptions for leaf in crashes_of(member)]
    return [exc]


def sole_crash(exc: Exception) -> Exception:
    """The one exception inside groups that wrap only it; ``exc`` itself when there are several."""
    while isinstance(exc, ExceptionGroup) and len(exc.exceptions) == 1:
        exc = exc.exceptions[0]
    return exc
