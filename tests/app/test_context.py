import os

import psutil
import pytest

from sermon_crawler.app.context import FetchOptions, process_start_time
from tests.factories import CHURCH


def test_process_start_time_of_a_live_process_is_a_float() -> None:
    assert isinstance(process_start_time(os.getpid()), float)


@pytest.mark.parametrize(
    "error", [psutil.NoSuchProcess(1), psutil.AccessDenied(1), psutil.ZombieProcess(1)]
)
def test_process_start_time_is_none_when_psutil_cannot_read_it(
    monkeypatch: pytest.MonkeyPatch, error: psutil.Error
) -> None:
    def boom(pid: int) -> psutil.Process:
        raise error

    monkeypatch.setattr(psutil, "Process", boom)
    assert process_start_time(1) is None


@pytest.mark.parametrize(
    ("archive", "index"),
    [(True, True), (False, False)],  # with --index; without archiving
)
def test_archive_only_needs_archiving_on_and_index_off(archive: bool, index: bool) -> None:
    with pytest.raises(ValueError, match="archive_only"):
        FetchOptions(church=CHURCH, archive=archive, archive_only=True, index=index)


def test_options_built_in_code_do_not_archive_unless_asked() -> None:
    options = FetchOptions(church=CHURCH)
    assert (options.archive, options.archive_only) == (False, False)
