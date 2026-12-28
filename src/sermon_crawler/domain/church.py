"""Churches whose sermons are crawled."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Church:
    """A congregation: ``slug`` identifies it; ``name`` is displayed and tagged."""

    slug: str
    name: str
    base_url: str
