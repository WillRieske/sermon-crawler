import asyncio
import errno
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import BinaryIO, ClassVar

import httpx
import pytest

from sermon_crawler.config import CHUNK_BYTES
from sermon_crawler.storage import downloader
from sermon_crawler.storage.downloader import DiskFull, DownloadRejected, download
from tests.fakes import MP3_BYTES, FakeClock

URL = "https://cdn.example/a.mp3"
Handler = Callable[[httpx.Request], httpx.Response]


def audio(
    content: bytes = MP3_BYTES,
    content_type: str = "audio/mpeg",
    headers: dict[str, str] | None = None,
) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"Content-Type": content_type, **(headers or {})}, content=content
        )

    return handler


async def fetch(
    handler: Handler,
    part: Path,
    clock: FakeClock | None = None,
    *,
    chunk_bytes: int = CHUNK_BYTES,
) -> int:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await download(
            client, URL, part, clock=clock or FakeClock(), chunk_bytes=chunk_bytes
        )


async def test_streams_the_body_to_the_part_file(tmp_path: Path) -> None:
    part = tmp_path / "a.mp3.part"
    assert await fetch(audio(), part) == len(MP3_BYTES)
    assert part.read_bytes() == MP3_BYTES


class _CountingWrites:
    """Wraps the real part file, recording the size of every write."""

    sizes: ClassVar[list[int]] = []

    def __init__(self, path: Path) -> None:
        self._handle = path.open("wb")

    def write(self, data: bytes) -> int:
        self.sizes.append(len(data))
        return self._handle.write(data)

    def __enter__(self) -> "_CountingWrites":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._handle.close()


async def test_a_body_spanning_many_chunks_is_written_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_CountingWrites, "sizes", [])
    monkeypatch.setattr(downloader, "_open_part", _CountingWrites)
    part = tmp_path / "a.part"
    assert await fetch(audio(), part, chunk_bytes=100) == len(MP3_BYTES)
    assert part.read_bytes() == MP3_BYTES
    assert _CountingWrites.sizes == [100] * 10 + [24]  # 1024 bytes in 100-byte chunks


@pytest.mark.parametrize(
    "content_type", ["application/octet-stream", "binary/octet-stream", "audio/mpeg; charset=x"]
)
async def test_accepted_content_types(tmp_path: Path, content_type: str) -> None:
    assert await fetch(audio(content_type=content_type), tmp_path / "a.part") == len(MP3_BYTES)


async def test_html_is_rejected_and_the_part_file_removed(tmp_path: Path) -> None:
    part = tmp_path / "a.mp3.part"
    with pytest.raises(DownloadRejected, match="text/html"):
        await fetch(audio(b"<html>", content_type="text/html"), part)
    assert not part.exists()


async def test_a_short_body_is_rejected(tmp_path: Path) -> None:
    part = tmp_path / "a.mp3.part"
    with pytest.raises(DownloadRejected, match="received"):
        await fetch(audio(headers={"Content-Length": "99999"}), part)
    assert not part.exists()


async def test_transient_status_is_retried(tmp_path: Path) -> None:
    responses = [httpx.Response(503), None]

    def handler(request: httpx.Request) -> httpx.Response:
        first = responses.pop(0)
        return first if first is not None else audio()(request)

    clock = FakeClock()
    assert await fetch(handler, tmp_path / "a.part", clock) == len(MP3_BYTES)
    assert clock.sleeps == [2.0]


async def test_a_connection_dropped_mid_body_restarts_the_file(tmp_path: Path) -> None:
    attempts = 0

    async def dropped() -> AsyncIterator[bytes]:
        yield MP3_BYTES[:500]
        raise httpx.ReadError("connection reset")

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(200, headers={"Content-Type": "audio/mpeg"}, content=dropped())
        return audio()(request)

    part = tmp_path / "a.part"
    clock = FakeClock()
    # Small chunks, so the first attempt's 500 bytes reach the file before the drop.
    assert await fetch(handler, part, clock, chunk_bytes=100) == len(MP3_BYTES)
    assert part.read_bytes() == MP3_BYTES  # not the dropped 500 bytes followed by the body
    assert clock.sleeps == [2.0]


async def test_404_is_not_retried(tmp_path: Path) -> None:
    part = tmp_path / "a.part"
    clock = FakeClock()
    with pytest.raises(httpx.HTTPStatusError):
        await fetch(lambda request: httpx.Response(404), part, clock)
    assert clock.sleeps == []
    assert not part.exists()


class _FullDisk:
    def __init__(self, path: Path) -> None:
        self._handle = path.open("wb")

    def write(self, data: bytes) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    def __enter__(self) -> "_FullDisk":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._handle.close()


async def test_disk_full_raises_disk_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(downloader, "_open_part", _FullDisk)
    part = tmp_path / "a.part"
    clock = FakeClock()
    with pytest.raises(DiskFull):
        await fetch(audio(), part, clock)
    assert not part.exists()
    assert clock.sleeps == []


def _unbuffered(path: Path) -> BinaryIO:
    return path.open("wb", buffering=0)


async def test_cancellation_removes_the_part_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = asyncio.Event()

    async def body() -> AsyncIterator[bytes]:
        yield MP3_BYTES
        started.set()
        await asyncio.Event().wait()
        yield b""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "audio/mpeg"}, content=body())

    monkeypatch.setattr(downloader, "_open_part", _unbuffered)
    part = tmp_path / "a.part"
    task = asyncio.create_task(fetch(handler, part, chunk_bytes=4))
    await started.wait()
    assert part.stat().st_size > 0
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not part.exists()


def _unlink_fails(self: Path, missing_ok: bool = False) -> None:
    raise OSError("unlink failed")


async def test_a_failing_cleanup_unlink_does_not_mask_the_original_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "unlink", _unlink_fails)
    with pytest.raises(httpx.HTTPStatusError):
        await fetch(lambda request: httpx.Response(404), tmp_path / "a.part")


async def test_a_failing_cleanup_unlink_still_reports_disk_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(downloader, "_open_part", _FullDisk)
    monkeypatch.setattr(Path, "unlink", _unlink_fails)
    with pytest.raises(DiskFull):
        await fetch(audio(), tmp_path / "a.part")
