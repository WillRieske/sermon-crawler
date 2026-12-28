"""The library lock at ``.state/lock`` (spec section 5, step 0)."""

from __future__ import annotations

import errno
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import IO

if sys.platform == "win32":
    import msvcrt

    def _try_lock(handle: IO[bytes]) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(handle: IO[bytes]) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(handle: IO[bytes]) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle: IO[bytes]) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


# os.link failures meaning "this file system cannot hard link", not "this name is busy".
_LINK_UNSUPPORTED_ERRNOS = frozenset({errno.EPERM, errno.ENOTSUP, errno.EXDEV})
_LINK_UNSUPPORTED_WINERRORS = frozenset({1, 50})  # INVALID_FUNCTION, NOT_SUPPORTED


def _no_start_time(pid: int) -> float | None:
    return None


def _parse(text: str) -> tuple[int | None, str | None]:
    pid_text, _, start = text.strip().partition(":")
    try:
        return int(pid_text), (start or None)
    except ValueError:
        return None, None


class LibraryLocked(Exception):
    """Another live process holds the library (spec E3)."""

    def __init__(self, pid: int | None) -> None:
        holder = "another process" if pid is None else f"process {pid}"
        super().__init__(f"the library is locked by {holder}")
        self.pid = pid


class LibraryLock:
    """An exclusive lock file holding the owner's PID and, when known, its start time.

    ``pid_alive`` must never be ``os.kill(pid, 0)``: on Windows signal 0 is CTRL_C_EVENT,
    which interrupts the target. The CLI passes ``psutil.pid_exists``.

    Windows reuses PIDs quickly, so a crashed holder's PID can later belong to an unrelated
    process. The file therefore reads ``<pid>:<start>`` when ``started`` knows the process's
    start time, and a live PID whose start time differs from the recorded one is a stale lock.

    ``started`` may be called for a PID that has since exited; it should return None rather
    than raise (an adapter over psutil must catch ``psutil.NoSuchProcess``).

    The lock file is published atomically (written to a temp file, then hard-linked into
    place), so a half-written lock is never visible. Taking over a stale lock is serialized
    by an OS byte-range lock on ``<lock>.guard``; the holder is re-read under it, so two
    contenders cannot both delete and recreate. The OS drops the byte-range lock when its
    process dies, so a crash never leaves the guard wedged. Only a file whose content was
    read under the guard is ever deleted; a file that is missing under the guard is simply
    created (exclusively), never unlinked.

    The file system must support hard links (NTFS and most POSIX file systems do; FAT32,
    exFAT and some network shares do not). Without them ``acquire`` raises OSError with a
    clear message rather than falling back to a non-atomic create.
    """

    def __init__(
        self,
        path: Path,
        pid_alive: Callable[[int], bool],
        *,
        pid: int | None = None,
        started: Callable[[int], float | None] = _no_start_time,
    ) -> None:
        self._path = path
        self._pid_alive = pid_alive
        self._pid = os.getpid() if pid is None else pid
        self._started = started

    def acquire(self) -> bool:
        """Take the lock; return True if a dead process's lock was taken over (E4)."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._create():
            return False
        with self._takeover_guard():
            try:  # re-read: it may have changed before the guard
                text = self._path.read_text(encoding="ascii")
            except FileNotFoundError:  # released since our create failed: just retry
                if self._create():
                    return False
                raise LibraryLocked(None) from None
            except UnicodeDecodeError:  # content that WAS read, but is corrupt
                text = ""
            except OSError:  # could not read it, so we must not delete it
                raise LibraryLocked(None) from None
            holder, recorded = _parse(text)
            if holder is not None and holder != self._pid and self._pid_alive(holder):
                current = self._started(holder)
                if recorded is None or current is None or repr(current) == recorded:
                    raise LibraryLocked(holder)
            try:
                self._path.unlink(missing_ok=True)
            except PermissionError:
                raise LibraryLocked(None) from None
            if not self._create():
                raise LibraryLocked(None)
        return True

    def release(self) -> None:
        """Remove the lock if this process holds it."""
        if self._holder()[0] == self._pid:
            self._path.unlink(missing_ok=True)

    def _takeover_guard(self) -> AbstractContextManager[None]:
        return self._hold_guard()

    @contextmanager
    def _hold_guard(self) -> Iterator[None]:
        """Hold the byte-range lock on the guard file; another taker in progress is a block."""
        guard = self._path.with_name(self._path.name + ".guard")
        with guard.open("ab") as handle:
            try:
                _try_lock(handle)
            except OSError:
                raise LibraryLocked(None) from None
            try:
                yield
            finally:
                _unlock(handle)

    def _create(self) -> bool:
        """Publish the lock file atomically; False if one already exists."""
        start = self._started(self._pid)
        content = str(self._pid) if start is None else f"{self._pid}:{start!r}"
        temp = self._path.with_name(f"{self._path.name}.{self._pid}.tmp")
        temp.write_text(content, encoding="ascii")
        try:
            os.link(temp, self._path)
        except FileExistsError:
            return False
        except OSError as error:
            if (
                error.errno not in _LINK_UNSUPPORTED_ERRNOS
                and getattr(error, "winerror", None) not in _LINK_UNSUPPORTED_WINERRORS
            ):
                raise
            msg = f"cannot create the library lock {self._path}: hard links are required ({error})"
            raise OSError(msg) from error
        finally:
            temp.unlink(missing_ok=True)
        return True

    def _holder(self) -> tuple[int | None, str | None]:
        """The recorded PID and start time; ``(None, None)`` if unreadable."""
        try:
            return _parse(self._path.read_text(encoding="ascii"))
        except (OSError, ValueError):
            return None, None
