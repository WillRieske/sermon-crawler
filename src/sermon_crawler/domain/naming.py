"""Library filenames (spec section 3.2)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.bible import Passage
from sermon_crawler.domain.sermon import Sermon

# Windows MAX_PATH is 260 including the terminating NUL, so a path may use 259 UTF-16 code
# units (an astral character such as an emoji is two).
MAX_PATH_CHARS = 259
DELIMITER = " - "
# Downloads stream to "<name>.part" and are renamed when complete; the budget reserves it.
PART_SUFFIX = ".part"
# Beyond the Windows-illegal characters: C0 and C1 controls, lone surrogates (they cannot be
# encoded as UTF-8), and characters that spoof how a name displays or make a field look
# empty: bidi marks and overrides, zero-width space, word joiner, and the byte-order mark.
_ILLEGAL = re.compile(
    r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f'
    r"\ud800-\udfff\u200b\u200e\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]"
)
# Zero-width (non-)joiners belong inside emoji and some scripts, but never at a field's edge.
_EDGE_JOINERS = " -\u200c\u200d"
# A hyphen with a space on each side would read as a delimiter. Lookarounds (not a plain
# str.replace) so "a - - b" converts both hyphens, not just the first.
_SPACED_HYPHEN = re.compile(r"(?<= )-(?= )")


class FilenameTooLong(Exception):
    """Even with the title removed, the path would exceed the limit."""


@dataclass(frozen=True)
class Filename:
    """A library filename and whether the title had to be shortened to fit."""

    name: str
    title_truncated: bool


def sanitize_field(text: str) -> str:
    """Make one filename field Windows-legal and unambiguous to split on the delimiter."""
    text = " ".join(text.split())  # first, so a tab or newline between words becomes a space
    text = _ILLEGAL.sub("", text)
    text = " ".join(text.split())  # again: removing "?" or "/" can leave adjacent spaces
    text = _SPACED_HYPHEN.sub("\u2013", text)
    previous = None
    while text != previous:
        previous = text
        text = text.strip(_EDGE_JOINERS).rstrip(".")
    return text


def passages_field(passages: Iterable[Passage]) -> str:
    """Render passages for a filename: ``1 Corinthians 1.1-2, John 3.16``."""
    return ", ".join(passage.display.replace(":", ".") for passage in passages)


def utf16_length(text: str) -> int:
    """Length in UTF-16 code units, which is how Windows counts path characters."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _fit(title: str, room: int) -> str:
    """The longest prefix of ``title`` within ``room`` UTF-16 units, never splitting a pair."""
    used = 0
    for index, char in enumerate(title):
        used += 2 if ord(char) > 0xFFFF else 1
        if used > room:
            return title[:index]
    return title


def _shorten(title: str, room: int) -> str:
    if room <= 0:
        return ""
    cut = _fit(title, room)
    if title[len(cut) : len(cut) + 1] not in ("", " ") and " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return sanitize_field(cut)


def build_filename(
    sermon: Sermon, fmt: AudioFormat, *, directory_length: int, max_path: int = MAX_PATH_CHARS
) -> Filename:
    """Name ``sermon``'s ``fmt`` file, omitting empty fields and truncating only the title."""
    series = sermon.series
    series_name = "" if series is None else sanitize_field(series.name)
    head = [
        field
        for field in (
            sermon.date.isoformat(),
            f"{series_name} {sermon.position:02d}" if series_name else "",
            sanitize_field(sermon.speaker.name if sermon.speaker else ""),
            sanitize_field(passages_field(sermon.passages)),
        )
        if field
    ]
    title = sanitize_field(sermon.title)
    extension = fmt.extension
    budget = max_path - directory_length - 1 - len(extension) - len(PART_SUFFIX)  # UTF-16 units
    full = DELIMITER.join([*head, title] if title else head)
    if utf16_length(full) <= budget:
        return Filename(full + extension, title_truncated=False)
    fixed = DELIMITER.join(head)
    if utf16_length(fixed) > budget:
        msg = (
            f"{directory_length + 1 + utf16_length(fixed) + len(extension) + len(PART_SUFFIX)} "
            f"characters without the title exceeds the {max_path}-character path limit"
        )
        raise FilenameTooLong(msg)
    short = _shorten(title, budget - utf16_length(fixed) - len(DELIMITER))
    name = DELIMITER.join([*head, short]) if short else fixed
    return Filename(name + extension, title_truncated=True)
