"""Fail when a tracked file's path or content names a configured church (ext spec 8.2).

The needles come from ``churches.toml``: each church's slug, its name, and its website's
host without ``www.``, matched case-insensitively. A slug or name also matches with its
words joined by a hyphen, an underscore, a space, or nothing, so a ``grace_fellowship``
folder and ``GraceFellowship`` in prose count as well. Words split at any run of characters
that are not letters or digits, and apostrophes are dropped first, so ``St. Mark's`` also
matches as ``st marks`` and ``stmarks``; the name as written matches too. An ``&`` in a name
also matches as ``and``, and a leading ``St``/``St.`` also matches as ``Saint``.

Needles match as bare substrings, with no word boundaries, so a short or common slug can hit
words that merely contain it (a ``grace`` slug hits "disgraceful"). That errs toward a false
alarm, never a missed leak; list a file that only trips such a match in the baseline.

Text is read as a person would: HTML entities, URL encoding and JSON ``\\uXXXX`` escapes are
undone, and a name split by HTML tags or comments still matches. A file is read in several
encodings (UTF-8, cp1252, UTF-16 and UTF-32), because one file can hold text in more than one.

With file arguments (the pre-commit hook passes the staged files), only those are checked.
With none, every tracked file is checked, and so is the baseline, whose every entry must
still hit: the baseline can only shrink.

Each baseline entry is ``path<TAB>fingerprint,...``: the fingerprints (a short SHA-256) name
the needles that file may hit, so a file cannot start naming a second church. The names
themselves never appear in the baseline, but the fingerprints are unsalted, so anyone with a
guessed name can check it against them. An entry that is new or widened relative to ``HEAD``
(an empty baseline when ``HEAD`` has none) is refused whenever the baseline is checked.
The baseline's entry lines are not scanned for needles; its comment lines are.

Only current content is read: a file's bytes on disk (pre-commit stashes unstaged edits
first, so the hook sees what is staged). Git history is never searched, so a name committed
with ``--no-verify``, or before its church was configured, stays in history unreported.
"""

from __future__ import annotations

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
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote_plus, urlsplit

ROOT = Path(__file__).resolve().parents[1]
BASELINE_ENTRY = "tests/fitness/leak_baseline.txt"
_SEPARATORS = re.compile(r"[\W_]+")
_APOSTROPHES = re.compile("['\u2019]")  # straight and curly
_JOINERS = ("-", "_", " ", "")
_JOINER_CHARS = re.compile("[-_]")
_JSON_ESCAPES = re.compile(r"\\u([0-9a-fA-F]{4})|\\/")
_JSON_SURROGATES = re.compile(r"\\u(d[89ab][0-9a-f]{2})\\u(d[c-f][0-9a-f]{2})", re.IGNORECASE)
_MARKUP = re.compile(r"<!--.*?-->|<[^<>]*>", re.DOTALL)
_SAINT_ABBREVIATIONS = ("st",)  # a leading word that also reads "saint"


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
            for form in (folded, folded.replace("&", " and ")) if "&" in folded else (folded,):
                for words in _word_lists(form):
                    if words:
                        found.update(joiner.join(words) for joiner in _JOINERS)
            if any(_word_lists(folded)):
                found.add(folded)
        host = (urlsplit(str(fields.get("url", ""))).hostname or "").removeprefix("www.")
        host = host.rstrip(".")
        if host:
            found.add(host)
            with contextlib.suppress(UnicodeError):
                found.add(host.encode("idna").decode("ascii"))
    return frozenset(found)


def _word_lists(form: str) -> list[list[str]]:
    """The words of ``form``, and the same words with a leading ``st`` read as ``saint``."""
    words = [word for word in _SEPARATORS.split(_APOSTROPHES.sub("", form)) if word]
    lists = [words]
    if len(words) > 1 and words[0] in _SAINT_ABBREVIATIONS:
        lists.append(["saint", *words[1:]])
    return lists


def _decode(text: str) -> str:
    """``text`` with HTML entities, JSON ``\\u`` escapes and URL encoding undone until stable."""

    def pair(match: re.Match[str]) -> str:
        high, low = int(match[1], 16), int(match[2], 16)
        return chr(0x10000 + ((high - 0xD800) << 10) + (low - 0xDC00))

    def escape(match: re.Match[str]) -> str:
        return "/" if match[1] is None else chr(int(match[1], 16))

    while True:
        step = _JSON_SURROGATES.sub(pair, text)
        step = unquote_plus(html.unescape(_JSON_ESCAPES.sub(escape, step)))
        if step == text:
            return text
        text = step


def _fold(text: str) -> str:
    """Width, case, accents, invisible characters, apostrophes and punctuation folded away."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) not in ("Mn", "Cf"))
    return _SEPARATORS.sub(" ", _APOSTROPHES.sub("", text)).strip()


def normalize(text: str) -> str:
    """``text`` as a person would read it, for matching names across renderings.

    Undoes HTML entities, URL encoding and JSON escapes, folds width and case, drops accents,
    invisible format characters and apostrophes, and turns every run of other punctuation or
    whitespace (a hard wrap, a tab, a non-breaking space) into one space.
    """
    return _fold(_decode(text))


def _renders_as_words(needle: str) -> bool:
    """Whether ``needle`` may match by its words; hyphen and underscore joinings may not.

    ``grace-fellowship`` and ``grace fellowship`` read alike once normalized, so only the
    spaced form (and a host) stands for them; the others match as written.
    """
    return "." in needle or not _JOINER_CHARS.search(needle)


def hits(text: str, needles: Iterable[str]) -> list[str]:
    """The needles that occur in ``text``, as written or once normalized, sorted.

    Normalized matching also tries ``text`` with HTML tags and comments replaced by a space,
    so ``<b>Grace</b><br>Fellowship`` matches; the text with its ``<`` left alone still matches
    as well, because a ``<`` in prose is not always a tag.
    """
    folded = text.casefold()
    decoded = _decode(text)
    views = {_fold(decoded)}
    if "<" in decoded:
        views.add(_fold(_MARKUP.sub(" ", decoded)))
    found = []
    for needle in needles:
        wanted = normalize(needle)
        if needle in folded or (
            wanted and _renders_as_words(needle) and any(wanted in view for view in views)
        ):
            found.append(needle)
    return sorted(found)


def decodings(data: bytes) -> list[str]:
    """Every reading of ``data`` that could hold text, without repeats.

    UTF-8 and cp1252 (accented letters), UTF-16 at both byte offsets in both orders, and
    UTF-32 in both orders. A byte-order mark decodes to an invisible character, so it needs no
    case of its own. Data that is plain ASCII with no NUL byte has only one reading.
    """
    if data.isascii() and b"\x00" not in data:
        return [data.decode("ascii")]
    readings = [
        data.decode("utf-8", errors="replace"),
        data.decode("cp1252", errors="replace"),
        data.decode("utf-16-le", errors="replace"),
        data.decode("utf-16-be", errors="replace"),
        data[1:].decode("utf-16-le", errors="replace"),
        data[1:].decode("utf-16-be", errors="replace"),
        data.decode("utf-32-le", errors="replace"),
        data.decode("utf-32-be", errors="replace"),
    ]
    return list(dict.fromkeys(readings))


def fingerprint(needle: str) -> str:
    """A short tag for ``needle``: not readable, but a guess at the needle can be checked."""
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
        file = root / path
        if content is not None and path in content:
            bodies = [content[path]]
        elif file.is_file():
            bodies = decodings(file.read_bytes())
        else:
            bodies = [""]
        found = sorted({needle for body in bodies for needle in hits(f"{path}\n{body}", needles)})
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


def committed_baseline(root: Path) -> dict[str, frozenset[str]]:
    """The baseline as of ``HEAD``; empty when there is no such commit or file.

    A first commit, or a ``HEAD`` without the file, allows nothing, so any entry is growth.
    """
    shown = subprocess.run(
        ["git", "show", f"HEAD:{BASELINE_ENTRY}"], cwd=root, capture_output=True, check=False
    )
    if shown.returncode != 0:
        return {}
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


def find_configs(root: Path) -> list[Path]:
    """Every church config that exists: ``SERMONS_CONFIG``, ``root``'s own, the main checkout's.

    ``churches.toml`` is gitignored, so a linked ``git worktree`` has none of its own; its
    git common directory leads back to the main checkout, which does. Each config adds its
    churches, so pointing ``SERMONS_CONFIG`` at a smaller file never hides the others.
    """
    candidates: list[Path] = []
    override = os.environ.get("SERMONS_CONFIG")
    if override:
        candidates.append(Path(override))
    candidates.append(root / "churches.toml")
    probe = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if probe.returncode == 0:
        candidates.append(Path(probe.stdout.decode("utf-8").strip()).parent / "churches.toml")
    unique: dict[Path, None] = {}
    for candidate in candidates:
        if candidate.is_file():
            unique.setdefault(candidate.resolve())
    return list(unique)


def main(argv: Sequence[str] | None = None, *, root: Path = ROOT) -> int:
    """Exit 0 when nothing leaks, else 1; print each leak and each stale baseline entry."""
    args = list(sys.argv[1:] if argv is None else argv)
    override = os.environ.get("SERMONS_CONFIG")
    if override and not Path(override).is_file():
        print(
            f"leak guard: SERMONS_CONFIG names {override}, which is not a file, "
            "so NOTHING was checked."
        )
        return 1
    configs = find_configs(root)
    if not configs:
        print(
            "leak guard: no churches.toml found here or in the main checkout, so NOTHING "
            "was checked. Create one, or point SERMONS_CONFIG at it."
        )
        return 1
    found: set[str] = set()
    for config in configs:
        try:
            config_needles = needles(config.read_text(encoding="utf-8-sig"))
        except UnicodeDecodeError as error:
            print(f"leak guard: {config.name} is not UTF-8, so it cannot be checked: {error}")
            return 1
        except tomllib.TOMLDecodeError as error:
            print(f"leak guard: {config.name} is not valid TOML, so it cannot be checked: {error}")
            return 1
        if not config_needles:
            print(
                f"leak guard: {config.name} names no churches, so NOTHING was checked "
                "(expected [churches.<slug>] tables with a name and url)."
            )
            return 1
        found |= config_needles
    full = not args
    paths = tracked_files(root) if full else [PureWindowsPath(arg).as_posix() for arg in args]
    report = check(
        paths,
        root,
        frozenset(found),
        read_baseline(root / BASELINE_ENTRY),
        full=full,
    )
    for finding in report.leaks:
        print(f"{finding.path}: names {', '.join(finding.needles)}")
    for path in report.stale:
        print(f"{path}: no longer names a church; remove it from {BASELINE_ENTRY}")
    grown: list[str] = []
    if full or BASELINE_ENTRY in paths:
        grown = baseline_growth(read_baseline(root / BASELINE_ENTRY), committed_baseline(root))
    for path in grown:
        print(f"{path}: added to or widened in {BASELINE_ENTRY}; the baseline can only shrink")
    return 1 if report.leaks or report.stale or grown else 0


if __name__ == "__main__":
    sys.exit(main())
