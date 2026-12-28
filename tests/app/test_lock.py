import os
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import pytest

from sermon_crawler.app.lock import LibraryLock, LibraryLocked


def never(pid: int) -> bool:
    return False


def test_acquire_writes_our_pid_and_release_removes_it(tmp_path: Path) -> None:
    path = tmp_path / ".state" / "lock"
    lock = LibraryLock(path, never, pid=100)
    assert lock.acquire() is False
    assert path.read_text(encoding="ascii") == "100"
    lock.release()
    assert not path.exists()


def test_a_live_holder_blocks(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("200", encoding="ascii")
    with pytest.raises(LibraryLocked) as caught:
        LibraryLock(path, lambda pid: pid == 200, pid=100).acquire()
    assert caught.value.pid == 200
    assert path.read_text(encoding="ascii") == "200"


@pytest.mark.parametrize("content", ["200", "not a pid", ""])
def test_a_dead_or_unreadable_holder_is_taken_over(tmp_path: Path, content: str) -> None:
    path = tmp_path / "lock"
    path.write_text(content, encoding="ascii")
    assert LibraryLock(path, never, pid=100).acquire() is True
    assert path.read_text(encoding="ascii") == "100"


def test_a_live_pid_with_a_different_start_time_is_a_reused_pid_and_is_taken_over(
    tmp_path: Path,
) -> None:
    path = tmp_path / "lock"
    path.write_text("200:1000.0", encoding="ascii")
    lock = LibraryLock(path, lambda pid: True, pid=100, started=lambda pid: 2000.0)
    assert lock.acquire() is True
    assert path.read_text(encoding="ascii") == "100:2000.0"


def test_a_live_pid_with_the_recorded_start_time_blocks(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("200:1000.0", encoding="ascii")
    with pytest.raises(LibraryLocked):
        LibraryLock(path, lambda pid: True, pid=100, started=lambda pid: 1000.0).acquire()


def test_release_leaves_another_process_lock_alone(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("200", encoding="ascii")
    LibraryLock(path, never, pid=100).release()
    assert path.read_text(encoding="ascii") == "200"


def test_a_lock_holding_our_own_pid_is_taken_over(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("100", encoding="ascii")
    assert LibraryLock(path, lambda pid: True, pid=100).acquire() is True
    assert path.read_text(encoding="ascii") == "100"


def test_a_recorded_start_time_with_an_unknown_current_one_fails_safe_to_blocked(
    tmp_path: Path,
) -> None:
    path = tmp_path / "lock"
    path.write_text("200:1000.0", encoding="ascii")
    with pytest.raises(LibraryLocked) as caught:
        LibraryLock(path, lambda pid: True, pid=100).acquire()
    assert caught.value.pid == 200


def test_garbage_start_time_of_a_dead_pid_is_taken_over(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("200:garbage", encoding="ascii")
    assert LibraryLock(path, never, pid=100).acquire() is True


def test_garbage_start_time_of_a_live_pid_is_a_reused_pid(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("200:garbage", encoding="ascii")
    lock = LibraryLock(path, lambda pid: True, pid=100, started=lambda pid: 5.0)
    assert lock.acquire() is True


def test_failing_to_recreate_after_takeover_reports_an_unknown_holder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "lock"
    path.write_text("200", encoding="ascii")
    lock = LibraryLock(path, never, pid=100)
    monkeypatch.setattr(lock, "_create", lambda: False)
    with pytest.raises(LibraryLocked) as caught:
        lock.acquire()
    assert caught.value.pid is None


def test_a_lock_that_cannot_be_deleted_is_reported_not_crashed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "lock"
    path.write_text("200", encoding="ascii")

    def refuse(self: Path, missing_ok: bool = False) -> None:
        if self == path:
            raise PermissionError(32, "in use")

    monkeypatch.setattr(Path, "unlink", refuse)
    with pytest.raises(LibraryLocked) as caught:
        LibraryLock(path, never, pid=100).acquire()
    assert caught.value.pid is None


def test_the_lock_is_never_visible_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "lock"
    seen: list[str] = []
    real_link = os.link

    def spy(src: Path, dst: Path) -> None:
        seen.append(Path(src).read_text(encoding="ascii"))
        real_link(src, dst)

    monkeypatch.setattr(os, "link", spy)
    LibraryLock(path, never, pid=100).acquire()
    assert seen == ["100"]
    assert [p.name for p in tmp_path.iterdir()] == ["lock"]


class _SlowStarter(LibraryLock):
    """A contender suspended after finding the lock held, before it takes over."""

    def __init__(self, *args: Any, rival: LibraryLock, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._rival = rival
        self.rival_won: bool | None = None

    def _takeover_guard(self) -> AbstractContextManager[None]:
        self.rival_won = self._rival.acquire()
        return super()._takeover_guard()


def test_two_contenders_on_a_stale_lock_only_one_wins(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("200", encoding="ascii")

    def alive(pid: int) -> bool:
        return pid != 200

    first = LibraryLock(path, alive, pid=100)
    second = _SlowStarter(path, alive, pid=101, rival=first)
    with pytest.raises(LibraryLocked) as caught:
        second.acquire()
    assert second.rival_won is True
    assert caught.value.pid == 100
    assert path.read_text(encoding="ascii") == "100"


def test_a_takeover_in_progress_blocks_a_second_taker(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("200", encoding="ascii")
    outcomes: list[int | None] = []

    def alive(pid: int) -> bool:
        # Called while the first taker holds the guard.
        try:
            LibraryLock(path, never, pid=101).acquire()
        except LibraryLocked as error:
            outcomes.append(error.pid)
        return False

    assert LibraryLock(path, alive, pid=100).acquire() is True
    assert outcomes == [None]
    assert path.read_text(encoding="ascii") == "100"


def test_a_leftover_guard_or_temp_file_does_not_wedge_the_library(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    (tmp_path / "lock.guard").write_text("dead", encoding="ascii")
    (tmp_path / "lock.100.tmp").write_text("", encoding="ascii")
    path.write_text("200", encoding="ascii")
    assert LibraryLock(path, never, pid=100).acquire() is True
    assert LibraryLock(tmp_path / "other", never, pid=100).acquire() is False


def test_a_lock_released_under_the_guard_is_simply_created(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("200", encoding="ascii")

    class Releasing(LibraryLock):
        def _takeover_guard(self) -> AbstractContextManager[None]:
            path.unlink()
            return super()._takeover_guard()

    assert Releasing(path, never, pid=101).acquire() is False
    assert path.read_text(encoding="ascii") == "101"


def test_the_guard_is_released_after_a_takeover(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("200", encoding="ascii")
    assert LibraryLock(path, never, pid=100).acquire() is True
    path.write_text("201", encoding="ascii")
    assert LibraryLock(path, never, pid=101).acquire() is True


def test_missing_hard_link_support_gives_a_clear_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unsupported(src: Path, dst: Path) -> None:
        raise OSError(1, "not supported")

    monkeypatch.setattr(os, "link", unsupported)
    with pytest.raises(OSError, match="hard links are required"):
        LibraryLock(tmp_path / "lock", never, pid=100).acquire()


def test_other_link_errors_propagate_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(src: Path, dst: Path) -> None:
        raise PermissionError(13, "access denied")

    monkeypatch.setattr(os, "link", denied)
    with pytest.raises(PermissionError, match="access denied"):
        LibraryLock(tmp_path / "lock", never, pid=100).acquire()


def test_non_ascii_corrupt_content_is_taken_over(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_bytes(b"\xff\xfe\x00")
    assert LibraryLock(path, never, pid=100).acquire() is True


def test_an_unreadable_lock_under_the_guard_is_not_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "lock"
    path.write_text("200", encoding="ascii")
    real_read = Path.read_text

    def deny(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == path:
            raise PermissionError(13, "denied")
        return real_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny)
    with pytest.raises(LibraryLocked) as caught:
        LibraryLock(path, never, pid=100).acquire()
    assert caught.value.pid is None
    monkeypatch.undo()
    assert path.read_text(encoding="ascii") == "200"


def test_a_rival_publishing_after_the_guarded_read_sees_it_missing_is_not_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "lock"
    path.write_text("200", encoding="ascii")
    rival = LibraryLock(path, never, pid=100)
    results: dict[str, bool] = {}
    real_read = Path.read_text

    class Releasing(LibraryLock):
        def _takeover_guard(self) -> AbstractContextManager[None]:
            path.unlink()  # the holder releases before our guarded read
            return super()._takeover_guard()

    def read_then_rival(self: Path, *args: Any, **kwargs: Any) -> str:
        try:
            return real_read(self, *args, **kwargs)
        except FileNotFoundError:
            if self == path:  # after the guarded read, before any unlink
                results["rival"] = rival.acquire()
            raise

    monkeypatch.setattr(Path, "read_text", read_then_rival)
    succeeded = 0
    try:
        Releasing(path, never, pid=101).acquire()
        succeeded += 1
    except LibraryLocked:
        pass
    assert results == {"rival": False}
    assert succeeded == 0  # exactly one acquire succeeded: the rival
    assert path.read_text(encoding="ascii") == "100"
