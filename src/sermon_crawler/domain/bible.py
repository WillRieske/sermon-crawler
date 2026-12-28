"""Bible books, their aliases, and Scripture passage parsing (spec section 3)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class Book(Enum):
    """The 66 books of the Protestant canon; each value is the canonical name."""

    GENESIS = "Genesis"
    EXODUS = "Exodus"
    LEVITICUS = "Leviticus"
    NUMBERS = "Numbers"
    DEUTERONOMY = "Deuteronomy"
    JOSHUA = "Joshua"
    JUDGES = "Judges"
    RUTH = "Ruth"
    FIRST_SAMUEL = "1 Samuel"
    SECOND_SAMUEL = "2 Samuel"
    FIRST_KINGS = "1 Kings"
    SECOND_KINGS = "2 Kings"
    FIRST_CHRONICLES = "1 Chronicles"
    SECOND_CHRONICLES = "2 Chronicles"
    EZRA = "Ezra"
    NEHEMIAH = "Nehemiah"
    ESTHER = "Esther"
    JOB = "Job"
    PSALMS = "Psalms"
    PROVERBS = "Proverbs"
    ECCLESIASTES = "Ecclesiastes"
    SONG_OF_SONGS = "Song of Songs"
    ISAIAH = "Isaiah"
    JEREMIAH = "Jeremiah"
    LAMENTATIONS = "Lamentations"
    EZEKIEL = "Ezekiel"
    DANIEL = "Daniel"
    HOSEA = "Hosea"
    JOEL = "Joel"
    AMOS = "Amos"
    OBADIAH = "Obadiah"
    JONAH = "Jonah"
    MICAH = "Micah"
    NAHUM = "Nahum"
    HABAKKUK = "Habakkuk"
    ZEPHANIAH = "Zephaniah"
    HAGGAI = "Haggai"
    ZECHARIAH = "Zechariah"
    MALACHI = "Malachi"
    MATTHEW = "Matthew"
    MARK = "Mark"
    LUKE = "Luke"
    JOHN = "John"
    ACTS = "Acts"
    ROMANS = "Romans"
    FIRST_CORINTHIANS = "1 Corinthians"
    SECOND_CORINTHIANS = "2 Corinthians"
    GALATIANS = "Galatians"
    EPHESIANS = "Ephesians"
    PHILIPPIANS = "Philippians"
    COLOSSIANS = "Colossians"
    FIRST_THESSALONIANS = "1 Thessalonians"
    SECOND_THESSALONIANS = "2 Thessalonians"
    FIRST_TIMOTHY = "1 Timothy"
    SECOND_TIMOTHY = "2 Timothy"
    TITUS = "Titus"
    PHILEMON = "Philemon"
    HEBREWS = "Hebrews"
    JAMES = "James"
    FIRST_PETER = "1 Peter"
    SECOND_PETER = "2 Peter"
    FIRST_JOHN = "1 John"
    SECOND_JOHN = "2 John"
    THIRD_JOHN = "3 John"
    JUDE = "Jude"
    REVELATION = "Revelation"

    @property
    def canonical(self) -> str:
        """The book's display name, e.g. ``1 Corinthians``."""
        return str(self.value)


# Extra names per book. For numbered books these are base names ("Cor"); the numeric,
# Roman, ordinal-word, and ordinal-suffix prefixes are added by book_names().
_ALIASES: dict[Book, tuple[str, ...]] = {
    Book.GENESIS: ("Gen", "Ge", "Gn"),
    Book.EXODUS: ("Exod", "Exo", "Ex"),
    Book.LEVITICUS: ("Lev", "Le", "Lv"),
    Book.NUMBERS: ("Num", "Nu", "Nm", "Nb"),
    Book.DEUTERONOMY: ("Deut", "De", "Dt"),
    Book.JOSHUA: ("Josh", "Jos", "Jsh"),
    Book.JUDGES: ("Judg", "Jdg", "Jg", "Jdgs"),
    Book.RUTH: ("Rth", "Ru"),
    Book.FIRST_SAMUEL: ("Sam", "Sm"),
    Book.SECOND_SAMUEL: ("Sam", "Sm"),
    Book.FIRST_KINGS: ("Kgs", "Ki", "Kin"),
    Book.SECOND_KINGS: ("Kgs", "Ki", "Kin"),
    Book.FIRST_CHRONICLES: ("Chron", "Chr", "Ch"),
    Book.SECOND_CHRONICLES: ("Chron", "Chr", "Ch"),
    Book.EZRA: ("Ezr",),
    Book.NEHEMIAH: ("Neh", "Ne"),
    Book.ESTHER: ("Esth", "Est", "Es"),
    Book.JOB: ("Jb",),
    Book.PSALMS: ("Psalm", "Ps", "Psa", "Pss", "Psm"),
    Book.PROVERBS: ("Prov", "Pro", "Prv", "Pr"),
    Book.ECCLESIASTES: ("Eccles", "Eccl", "Ecc", "Ec", "Qoh"),
    Book.SONG_OF_SONGS: ("Song of Solomon", "Song", "Sg", "SOS", "Canticles"),
    Book.ISAIAH: ("Isa", "Is"),
    Book.JEREMIAH: ("Jer", "Je", "Jr"),
    Book.LAMENTATIONS: ("Lam", "La"),
    Book.EZEKIEL: ("Ezek", "Eze", "Ezk"),
    Book.DANIEL: ("Dan", "Da", "Dn"),
    Book.HOSEA: ("Hos", "Ho"),
    Book.JOEL: ("Jl",),
    Book.AMOS: ("Am",),
    Book.OBADIAH: ("Obad", "Ob"),
    Book.JONAH: ("Jon", "Jnh"),
    Book.MICAH: ("Mic", "Mc"),
    Book.NAHUM: ("Nah", "Na"),
    Book.HABAKKUK: ("Hab", "Hb"),
    Book.ZEPHANIAH: ("Zeph", "Zep", "Zp"),
    Book.HAGGAI: ("Hag", "Hg"),
    Book.ZECHARIAH: ("Zech", "Zec", "Zc"),
    Book.MALACHI: ("Mal", "Ml"),
    Book.MATTHEW: ("Matt", "Mt"),
    Book.MARK: ("Mrk", "Mk"),
    Book.LUKE: ("Luk", "Lk"),
    Book.JOHN: ("Jhn", "Jn"),
    Book.ACTS: ("Act", "Ac"),
    Book.ROMANS: ("Rom", "Ro", "Rm"),
    Book.FIRST_CORINTHIANS: ("Cor", "Co"),
    Book.SECOND_CORINTHIANS: ("Cor", "Co"),
    Book.GALATIANS: ("Gal", "Ga"),
    Book.EPHESIANS: ("Eph", "Ephes"),
    Book.PHILIPPIANS: ("Phil", "Php", "Pp"),
    Book.COLOSSIANS: ("Col",),
    Book.FIRST_THESSALONIANS: ("Thess", "Thes", "Th"),
    Book.SECOND_THESSALONIANS: ("Thess", "Thes", "Th"),
    Book.FIRST_TIMOTHY: ("Tim", "Ti"),
    Book.SECOND_TIMOTHY: ("Tim", "Ti"),
    Book.TITUS: ("Tit",),
    Book.PHILEMON: ("Philem", "Phm", "Pm"),
    Book.HEBREWS: ("Heb",),
    Book.JAMES: ("Jas", "Jm"),
    Book.FIRST_PETER: ("Pet", "Pe", "Pt"),
    Book.SECOND_PETER: ("Pet", "Pe", "Pt"),
    Book.FIRST_JOHN: ("Jhn", "Jn", "Jo"),
    Book.SECOND_JOHN: ("Jhn", "Jn", "Jo"),
    Book.THIRD_JOHN: ("Jhn", "Jn", "Jo"),
    Book.JUDE: ("Jud", "Jd"),
    Book.REVELATION: ("Rev", "Re", "Revelations"),
}

_NUMBERED = re.compile(r"([1-3]) (.+)")
_PREFIXES: dict[int, tuple[str, ...]] = {
    1: ("1", "I", "First", "1st"),
    2: ("2", "II", "Second", "2nd"),
    3: ("3", "III", "Third", "3rd"),
}


def book_names(book: Book) -> frozenset[str]:
    """Every human-readable name that identifies ``book``, canonical name included."""
    numbered = _NUMBERED.fullmatch(book.value)
    if numbered is None:
        return frozenset({book.value, *_ALIASES[book]})
    bases = {numbered.group(2), *_ALIASES[book]}
    prefixes = _PREFIXES[int(numbered.group(1))]
    return frozenset(f"{prefix} {base}" for prefix in prefixes for base in bases)


def _normalize(name: str) -> str:
    return re.sub(r"[\s.]", "", name).casefold()


def _build_lookup() -> dict[str, Book]:
    lookup: dict[str, Book] = {}
    for book in Book:
        for name in book_names(book):
            key = _normalize(name)
            claimed = lookup.setdefault(key, book)
            if claimed is not book:
                msg = f"alias {key!r} names both {claimed.name} and {book.name}"
                raise ValueError(msg)
    return lookup


_LOOKUP = _build_lookup()

# Spacing around ':' ',' ';' and every dash is normalized in one pass so cleaning is
# idempotent (sequential passes could re-expose a space a later pass then removes).
_PUNCTUATION = re.compile(r"\s*([:;,\-\u2010-\u2015])\s*")
_SPLIT = re.compile(r"(?P<book>(?:[1-3]\s*)?[^\d]+?)\s*(?P<ref>\d.*)?")


def _punctuation(match: re.Match[str]) -> str:
    mark = match.group(1)
    if mark == ":":
        return ":"
    if mark in ",;":
        return f"{mark} "
    return "-"


def clean_passage_text(raw: str) -> str:
    """Collapse whitespace, tighten ``:`` and dashes, and space ``,`` and ``;`` evenly."""
    collapsed = " ".join(raw.split())
    return _PUNCTUATION.sub(_punctuation, collapsed).strip()


@dataclass(frozen=True)
class Passage:
    """A Scripture reference: the site's ``raw`` text plus its parsed form."""

    raw: str
    book: Book | None
    reference: str

    @property
    def display(self) -> str:
        """Canonical book name and reference, or the cleaned text when unparsed."""
        if self.book is None:
            return self.reference
        return f"{self.book.canonical} {self.reference}".strip()


def parse_passage(raw: str) -> Passage:
    """Parse site passage text such as ``1 Cor. 1:1-2`` or ``Luke 12 : 35-48``."""
    text = clean_passage_text(raw)
    match = _SPLIT.fullmatch(text)
    if match is not None:
        book = _LOOKUP.get(_normalize(match.group("book")))
        if book is not None:
            return Passage(raw=raw, book=book, reference=(match.group("ref") or "").strip())
    return Passage(raw=raw, book=None, reference=text)


def book_from_name(text: str) -> Book | None:
    """Resolve a book name or alias (``luke``, ``1 Cor``, ``First John``), else None."""
    return _LOOKUP.get(_normalize(clean_passage_text(text)))
