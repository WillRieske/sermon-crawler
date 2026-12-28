from pathlib import Path

from sermon_crawler.storage.paths import LibraryPaths, run_stamp
from tests.factories import CHURCH
from tests.fakes import START


def test_library_layout_matches_the_spec() -> None:
    paths = LibraryPaths(Path("lib"), CHURCH)
    assert paths.church_dir == Path("lib/Grace Fellowship")
    assert paths.lock == Path("lib/.state/lock")
    assert paths.catalog == Path("lib/.state/catalog/grace-fellowship.json")
    assert paths.ledger == Path("lib/.state/state.db")
    assert paths.index == Path("lib/Grace Fellowship/index.csv")
    assert paths.run_dir("s") == Path("lib/.state/runs/s")
    assert paths.fallback_index("s") == Path("lib/Grace Fellowship/index.s.csv")


def test_run_stamp_is_filesystem_safe() -> None:
    assert run_stamp(START) == "2026-10-01T12-00-00"
