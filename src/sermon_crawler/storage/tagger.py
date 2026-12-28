"""ID3v2.3 tags (spec section 4.4). v2.3 because Windows Explorer does not read v2.4."""

from __future__ import annotations

from pathlib import Path

from mutagen.id3 import (
    ID3,
    TALB,
    TCON,
    TDRC,
    TIT2,
    TPE1,
    TPE2,
    TPUB,
    TRCK,
    TXXX,
    WOAS,
    ID3NoHeaderError,
)

from sermon_crawler.domain.sermon import Sermon

GENRE = "Sermon"
SCRIPTURE = "Scripture"
_UTF16 = 1  # ID3v2.3 has no UTF-8 text encoding
_OWNED_FRAMES = (
    "TIT2",
    "TPE1",
    "TPE2",
    "TPUB",
    "TALB",
    "TRCK",
    "TDRC",
    "TCON",
    f"TXXX:{SCRIPTURE}",
    "WOAS",
)


class TaggingFailed(Exception):
    """The file could not be tagged, e.g. a media player has it locked (spec E17)."""


def write_tags(path: Path, sermon: Sermon) -> None:
    """Replace this tool's frames on ``path`` with ``sermon``'s metadata."""
    try:
        _write(path, sermon)
    except Exception as exc:
        msg = f"{type(exc).__name__}: {exc}"
        raise TaggingFailed(msg) from exc


def _write(path: Path, sermon: Sermon) -> None:
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    for frame_id in _OWNED_FRAMES:
        tags.delall(frame_id)
    church = sermon.church.name
    tags.add(TIT2(encoding=_UTF16, text=sermon.title))
    if sermon.speaker is not None:
        tags.add(TPE1(encoding=_UTF16, text=sermon.speaker.name))
    tags.add(TPE2(encoding=_UTF16, text=church))
    tags.add(TPUB(encoding=_UTF16, text=church))
    if sermon.series is not None:
        tags.add(TALB(encoding=_UTF16, text=sermon.series.name))
    if sermon.position is not None and sermon.series_size is not None:
        tags.add(TRCK(encoding=_UTF16, text=f"{sermon.position}/{sermon.series_size}"))
    tags.add(TDRC(encoding=_UTF16, text=sermon.date.isoformat()))
    tags.add(TCON(encoding=_UTF16, text=GENRE))
    if sermon.passages:
        scripture = "; ".join(passage.raw for passage in sermon.passages)
        tags.add(TXXX(encoding=_UTF16, desc=SCRIPTURE, text=scripture))
    tags.add(WOAS(url=sermon.page_url))
    tags.update_to_v23()
    tags.save(path, v2_version=3)
