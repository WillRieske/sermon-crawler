"""Fail when a tracked file's path or content names a configured church (ext spec 8.2).

The needles come from ``churches.toml``: each church's slug, its name, and its website's
host without ``www.``, matched case-insensitively. A slug or name also matches with its
words joined by a hyphen, an underscore, a space, or nothing, so a ``grace_fellowship``
folder and ``GraceFellowship`` in prose count as well. Words split at any run of characters
that are not letters or digits, and apostrophes are dropped first, so ``St. Mark's`` also
matches as ``st marks`` and ``stmarks``; the name as written matches too.

Needles match as bare substrings, with no word boundaries, so a short or common slug can hit
words that merely contain it (a ``grace`` slug hits "disgraceful"). That errs toward a false
alarm, never a missed leak; list a file that only trips such a match in the baseline.

With file arguments (the pre-commit hook passes the staged files), only those are checked.
With none, every tracked file is checked, and so is the baseline, whose every entry must
still hit: the baseline can only shrink.

Each baseline entry is ``path<TAB>fingerprint,...``: the fingerprints (a short SHA-256) name
the needles that file may hit, so a file cannot start naming a second church, and the names
themselves never appear in the baseline. An entry that is new or widened relative to ``HEAD``
is refused whenever the baseline is checked. The baseline's entry lines are not scanned for
needles; its comment lines are.

Only current content is read: a file's bytes on disk (pre-commit stashes unstaged edits
first, so the hook sees what is staged). Git history is never searched, so a name committed
with ``--no-verify``, or before its church was configured, stays in history unreported.
"""

from __future__ import annotations

import codecs
import contextlib
import hashlib
import html
import os
import re
import subprocess
import sys
import tomllib
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote_plus, urlsplit

ROOT = Path(__file__).resolve().parents[1]
BASELINE_ENTRY = "tests/fitness/leak_baseline.txt"
_SEPARATORS = re.compile(r"[\W_]+")
_APOSTROPHES = re.compile("['\u2019]")  # straight and curly
_JOINERS = ("-", "_", " ", "")
_JOINER_CHARS = re.compile("[-_]")


@dataclass(frozen=True)
class Finding:
    """A path whose name or content holds at least one needle."""

    path: str
    needles: tuple[str, ...]


@dataclass(frozen=True)
class Report:
    """Hits outside the baseline, and baseline entries that no longer hit."""

    leaks: tuple[Finding, ...]
    stale: tuple[str, ...]


def needles(config_text: str) -> frozenset[str]:
    """Every string that would identify a church in ``config_text`` (case-folded)."""
    found: set[str] = set()
    churches = tomllib.loads(config_text).get("churches", {})
    for slug, entry in churches.items() if isinstance(churches, dict) else ():
        fields = entry if isinstance(entry, dict) else {}
        for label in (str(slug), str(fields.get("name", ""))):
            folded = " ".join(label.casefold().split())
            words = [word for word in _SEPARATORS.split(_APOSTROPHES.sub("", folded)) if word]
            if words:
                found.add(folded)
                found.update(joiner.join(words) for joiner in _JOINERS)
        host = (urlsplit(str(fields.get("url", ""))).hostname or "").removeprefix("www.")
        host = host.rstrip(".")
        if host:
            found.add(host)
            with contextlib.suppress(UnicodeError):
                found.add(host.encode("idna").decode("ascii"))
    return frozenset(found)


def normalize(text: str) -> str:
    """``text`` as a person would read it, for matching names across renderings.

    Undoes HTML entities and URL encoding, folds width and case, drops accents, invisible
    format characters and apostrophes, and turns every run of other punctuation or
    whitespace (a hard wrap, a tab, a non-breaking space) into one space.
    """
    text = unquote_plus(html.unescape(text))
    text = unicodedata.normalize("NFKC", text).casefold()
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) not in ("Mn", "Cf"))
    return _SEPARATORS.sub(" ", _APOSTROPHES.sub("", text)).strip()


def _renders_as_words(needle: str) -> bool:
    """Whether ``needle`` may match by its words; hyphen and underscore joinings may not.

    ``grace-fellowship`` and ``grace fellowship`` read alike once normalized, so only the
    spaced form (and a host) stands for them; the others match as written.
    """
    return "." in needle or not _JOINER_CHARS.search(needle)


def hits(text: str, needles: Iterable[str]) -> list[str]:
    """The needles that occur in ``text``, as written or once normalized, sorted."""
    folded = text.casefold()
    readable = normalize(text)
    found = []
    for needle in needles:
        wanted = normalize(needle)
        if needle in folded or (wanted and _renders_as_words(needle) and wanted in readable):
            found.append(needle)
    return sorted(found)


def decode_text(data: bytes) -> str:
    """``data`` as text: UTF-16/32 when a byte-order mark or the NUL pattern says so."""
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return data.decode("utf-32", errors="replace")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    if data.count(0) * 4 > len(data):  # UTF-16 without a mark has a NUL in every other byte
        encoding = "utf-16-le" if data[1::2].count(0) >= data[0::2].count(0) else "utf-16-be"
        return data.decode(encoding, errors="replace")
    return data.decode("utf-8", errors="replace")


def fingerprint(needle: str) -> str:
    """A short, non-reversible tag for ``needle``, safe to commit in the baseline."""
    return hashlib.sha256(needle.encode("utf-8")).hexdigest()[:12]


def scan(
    paths: Iterable[str],
    root: Path,
    needles: frozenset[str],
    *,
    content: Mapping[str, str] | None = None,
) -> list[Finding]:
    """Check each path's name, and its content when it exists, in the order given.

    ``content`` replaces what is read from disk for the paths it names.
    """
    findings: list[Finding] = []
    for path in paths:
        text = path
        file = root / path
        if content is not None and path in content:
            text += "\n" + content[path]
        elif file.is_file():
            text += "\n" + decode_text(file.read_bytes())
        found = hits(text, needles)
        if found:
            findings.append(Finding(path, tuple(found)))
    return findings


def parse_baseline(text: str) -> dict[str, frozenset[str]]:
    """Each allowed path with its needles' fingerprints; ``#`` lines are comments."""
    entries: dict[str, frozenset[str]] = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        path, _, tags = line.partition("\t")
        entries[path.strip()] = frozenset(tag.strip() for tag in tags.split(",") if tag.strip())
    return entries


def read_baseline(path: Path) -> dict[str, frozenset[str]]:
    """The baseline at ``path``, or nothing when there is no such file."""
    if not path.exists():
        return {}
    return parse_baseline(path.read_text(encoding="utf-8"))


def baseline_comments(path: Path) -> str:
    """The baseline's comment lines, which are scanned like any other content."""
    if not path.exists():
        return ""
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if line.startswith("#"))


def baseline_growth(
    current: Mapping[str, frozenset[str]], previous: Mapping[str, frozenset[str]]
) -> list[str]:
    """Entries of ``current`` that are new, or allow more needles, than in ``previous``.

    A ``previous`` entry with no fingerprints is a pre-fingerprint line, which allowed any
    needle, so converting it to fingerprints is not growth.
    """
    return sorted(
        path
        for path, tags in current.items()
        if path not in previous or (previous[path] and tags - previous[path])
    )


def committed_baseline(root: Path) -> dict[str, frozenset[str]] | None:
    """The baseline as of ``HEAD``, or None when there is no such commit or file."""
    shown = subprocess.run(
        ["git", "show", f"HEAD:{BASELINE_ENTRY}"], cwd=root, capture_output=True, check=False
    )
    if shown.returncode != 0:
        return None
    return parse_baseline(shown.stdout.decode("utf-8"))


def tracked_files(root: Path) -> list[str]:
    """Every path git tracks under ``root``, with forward slashes."""
    listing = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True)
    return [path for path in listing.stdout.decode("utf-8").split("\0") if path]


def check(
    paths: Iterable[str],
    root: Path,
    needles: frozenset[str],
    baseline: Mapping[str, frozenset[str]],
    *,
    full: bool,
) -> Report:
    """Scan ``paths``; with ``full``, also report baseline entries that no longer hit."""
    comments = {BASELINE_ENTRY: baseline_comments(root / BASELINE_ENTRY)}
    findings = scan(paths, root, needles, content=comments)

    def allowed(finding: Finding) -> bool:
        tags = baseline.get(finding.path)
        if tags is None:
            return False
        # Needles that read alike once normalized (hyphenated and spaced) stand for one church.
        permitted = {normalize(n) for n in needles if fingerprint(n) in tags}
        return all(fingerprint(n) in tags or normalize(n) in permitted for n in finding.needles)

    leaks = tuple(finding for finding in findings if not allowed(finding))
    stale = tuple(sorted(set(baseline) - {finding.path for finding in findings})) if full else ()
    return Report(leaks, stale)


def find_config(root: Path) -> Path | None:
    """The church config: ``SERMONS_CONFIG``, else ``root``'s own, else the main checkout's.

    ``churches.toml`` is gitignored, so a linked ``git worktree`` has none of its own; its
    git common directory leads back to the main checkout, which does.
    """
    override = os.environ.get("SERMONS_CONFIG")
    if override:
        return Path(override)
    own = root / "churches.toml"
    if own.exists():
        return own
    probe = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        return None
    main_checkout = Path(probe.stdout.decode("utf-8").strip()).parent / "churches.toml"
    return main_checkout if main_checkout.exists() else None


def main(argv: Sequence[str] | None = None, *, root: Path = ROOT) -> int:
    """Exit 0 when nothing leaks, else 1; print each leak and each stale baseline entry."""
    args = list(sys.argv[1:] if argv is None else argv)
    config = find_config(root)
    if config is None or not config.exists():
        if os.environ.get("CI") == "true":
            print("leak guard: no churches.toml (CI), so there are no church names to look for.")
            return 0
        print(
            "leak guard: no churches.toml found here or in the main checkout, so NOTHING "
            "was checked. Create one, or point SERMONS_CONFIG at it."
        )
        return 1
    try:
        found = needles(config.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError as error:
        print(f"leak guard: churches.toml is not UTF-8, so it cannot be checked: {error}")
        return 1
    except tomllib.TOMLDecodeError as error:
        print(f"leak guard: churches.toml is not valid TOML, so it cannot be checked: {error}")
        return 1
    if not found:
        print(
            "leak guard: churches.toml names no churches, so NOTHING was checked "
            "(expected [churches.<slug>] tables with a name and url)."
        )
        return 1
    full = not args
    paths = tracked_files(root) if full else [Path(arg).as_posix() for arg in args]
    report = check(
        paths,
        root,
        found,
        read_baseline(root / BASELINE_ENTRY),
        full=full,
    )
    for finding in report.leaks:
        print(f"{finding.path}: names {', '.join(finding.needles)}")
    for path in report.stale:
        print(f"{path}: no longer names a church; remove it from {BASELINE_ENTRY}")
    grown: list[str] = []
    if full or BASELINE_ENTRY in paths:
        previous = committed_baseline(root)
        if previous is not None:
            grown = baseline_growth(read_baseline(root / BASELINE_ENTRY), previous)
    for path in grown:
        print(f"{path}: added to or widened in {BASELINE_ENTRY}; the baseline can only shrink")
    return 1 if report.leaks or report.stale or grown else 0


if __name__ == "__main__":
    sys.exit(main())
