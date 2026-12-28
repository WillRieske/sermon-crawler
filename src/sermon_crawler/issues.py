"""How adapters report recoverable problems to the run (spec section 6)."""

from typing import Protocol


class IssueLog(Protocol):
    """Receives the current run's errors and warnings."""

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
        """Record a failure the run recovered from."""
        ...

    def warning(
        self,
        stage: str,
        kind: str,
        message: str,
        *,
        sermon_id: str | None = None,
        url: str | None = None,
    ) -> None:
        """Record a notable condition that is not a failure."""
        ...
