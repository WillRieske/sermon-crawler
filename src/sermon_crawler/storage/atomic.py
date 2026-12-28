"""Write-then-rename, so readers never see a half-written file."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from pathlib import Path
from typing import TextIO


def _replace(path: Path, fill: Callable[[Path], None]) -> None:
    """Have ``fill`` write a temp file beside ``path``, then replace ``path`` with it.

    On any failure, including the final replace (e.g. the file is open in Excel), the
    temp file is removed and the exception propagates; ``path`` keeps its old content.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.tmp")
    try:
        fill(temp)
        temp.replace(path)
    except BaseException:
        # A failing cleanup must not mask the error that got us here.
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)
        raise


def write_atomic(path: Path, write: Callable[[TextIO], None], *, encoding: str = "utf-8") -> None:
    """Write text via ``write`` so that readers never see a half-written ``path``."""

    def fill(temp: Path) -> None:
        with temp.open("w", encoding=encoding, newline="") as handle:
            write(handle)
            handle.flush()
            os.fsync(handle.fileno())

    _replace(path, fill)


def write_atomic_bytes(path: Path, data: bytes) -> None:
    """Replace ``path`` with exactly ``data``, so that readers never see a half-written file."""

    def fill(temp: Path) -> None:
        with temp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

    _replace(path, fill)
