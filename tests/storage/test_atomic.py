import os
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

import pytest

from sermon_crawler.storage.atomic import write_atomic, write_atomic_bytes


def _writes(text: str) -> Callable[[TextIO], None]:
    def write(handle: TextIO) -> None:
        handle.write(text)

    return write


def test_write_atomic_creates_parents_and_replaces(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "file.txt"
    write_atomic(path, _writes("one"))
    write_atomic(path, _writes("two"))
    assert path.read_text(encoding="utf-8") == "two"
    assert not (path.parent / "file.txt.tmp").exists()


def test_a_failed_write_leaves_the_old_file_intact(tmp_path: Path) -> None:
    path = tmp_path / "file.txt"
    path.write_text("old", encoding="utf-8")

    def explode(handle: TextIO) -> None:
        handle.write("partial")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        write_atomic(path, explode)
    assert path.read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "file.txt.tmp").exists()


def test_the_temp_file_is_fsynced_before_the_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced: list[int] = []
    monkeypatch.setattr(os, "fsync", synced.append)
    write_atomic(tmp_path / "file.txt", _writes("data"))
    assert len(synced) == 1


def test_a_failing_cleanup_unlink_does_not_mask_the_original_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def replace_fails(self: Path, target: object) -> Path:
        raise PermissionError("replace failed")

    def unlink_fails(self: Path, missing_ok: bool = False) -> None:
        raise OSError("unlink failed")

    monkeypatch.setattr(Path, "replace", replace_fails)
    monkeypatch.setattr(Path, "unlink", unlink_fails)
    with pytest.raises(PermissionError, match="replace failed"):
        write_atomic(tmp_path / "file.txt", _writes("data"))


def test_a_failed_replace_removes_the_temp_file_and_keeps_the_old_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "file.txt"
    path.write_text("old", encoding="utf-8")

    def replace_fails(self: Path, target: object) -> Path:
        raise PermissionError("locked by Excel")

    monkeypatch.setattr(Path, "replace", replace_fails)
    with pytest.raises(PermissionError, match="locked by Excel"):
        write_atomic(path, _writes("new"))
    monkeypatch.undo()
    assert path.read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "file.txt.tmp").exists()


def test_a_temp_file_left_by_an_earlier_crash_is_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "file.txt"
    (tmp_path / "file.txt.tmp").write_text("stale leftover that is much longer", encoding="utf-8")
    write_atomic(path, _writes("fresh"))
    assert path.read_text(encoding="utf-8") == "fresh"
    assert not (tmp_path / "file.txt.tmp").exists()


def test_write_atomic_bytes_writes_exactly_the_bytes_and_leaves_no_temp_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "churches.toml"
    data = b"\xef\xbb\xbf# BOM and CRLF kept\r\n"
    write_atomic_bytes(path, data)
    assert path.read_bytes() == data
    assert list(tmp_path.iterdir()) == [path]
