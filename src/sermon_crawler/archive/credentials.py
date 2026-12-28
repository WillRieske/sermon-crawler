"""Internet Archive keys, from the environment or ``.env`` (spec section 5.3)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ACCESS_KEY = "IA_ACCESS_KEY"
SECRET_KEY = "IA_SECRET_KEY"


@dataclass(frozen=True)
class IaKeys:
    """An Internet Archive key pair. The secret is left out of ``repr`` so it is never logged."""

    access: str
    secret: str = field(repr=False)

    def authorization(self) -> str:
        """The ``Authorization`` header value Save Page Now expects."""
        return f"LOW {self.access}:{self.secret}"


class KeysError(Exception):
    """The keys cannot be determined: a usage error (spec E1). Messages never hold key values."""


class KeysIncomplete(KeysError):
    """Exactly one of the two keys is set: a usage error (spec E1)."""


class KeysUnreadable(KeysError):
    """The ``.env`` file exists but cannot be read or decoded: a usage error (spec E1)."""


class KeysMalformed(KeysError):
    """A key holds a space, a control character, or a non-ASCII one: a usage error (spec E1).

    Such a value cannot go in an ``Authorization`` header, and the HTTP library's refusal would
    quote it, so it is stopped here, with a message that names the variable and never the value.
    """


def _is_header_safe(value: str) -> bool:
    return value.isascii() and value.isprintable() and " " not in value


def _read_dotenv(dotenv_path: Path) -> Mapping[str, str | None]:
    """The ``.env`` file's values, or none when there is no file.

    Raises:
        KeysUnreadable: the file exists but cannot be read or decoded. The message names the
            file and the failure type only, as a decode error would quote the file's bytes.

    """
    if not dotenv_path.is_file():
        return {}
    try:
        # interpolate=False: a secret containing "${...}" must stay literal.
        return dotenv_values(dotenv_path, encoding="utf-8", interpolate=False)
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"cannot read {dotenv_path} ({type(exc).__name__}); fix or remove it"
        raise KeysUnreadable(msg) from None


def load_keys(environ: Mapping[str, str], dotenv_path: Path) -> IaKeys | None:
    """Both keys, or None when neither is set.

    The environment wins over ``.env``; a blank or whitespace-only value counts as unset in
    either place.

    Raises:
        KeysIncomplete: exactly one key is set.
        KeysUnreadable: the ``.env`` file exists but cannot be read.
        KeysMalformed: a key holds a space, a control character, or a non-ASCII character,
            such as the line break inside a quoted ``.env`` value that spans two lines.

    """
    from_file = _read_dotenv(dotenv_path)
    values = {
        name: (environ.get(name) or "").strip() or (from_file.get(name) or "").strip()
        for name in (ACCESS_KEY, SECRET_KEY)
    }
    present = [name for name, value in values.items() if value]
    if not present:
        return None
    if len(present) == 1:
        missing = SECRET_KEY if present == [ACCESS_KEY] else ACCESS_KEY
        msg = (
            f"{present[0]} is set but {missing} is not; set both to archive with keys, "
            "or neither to archive anonymously"
        )
        raise KeysIncomplete(msg)
    for name, value in values.items():
        if not _is_header_safe(value):
            msg = (
                f"{name} holds a space, a control character, or a non-ASCII character "
                "(a stray line break?); fix it in the environment or .env"
            )
            raise KeysMalformed(msg)
    return IaKeys(access=values[ACCESS_KEY], secret=values[SECRET_KEY])
