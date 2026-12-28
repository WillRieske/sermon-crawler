"""``churches.toml``: the user's churches, each naming its adapter (extension spec 4.1)."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sermon_crawler.clock import Clock
from sermon_crawler.domain.church import Church
from sermon_crawler.domain.naming import sanitize_field
from sermon_crawler.sources.protocol import Adapter, Detection, SermonSource
from sermon_crawler.sources.registry import ADAPTERS
from sermon_crawler.sources.web_address import check_web_address

CONFIG_FILENAME = "churches.toml"
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class ConfigMissing(Exception):
    """There is no church config file (extension spec E36)."""


class ConfigInvalid(Exception):
    """The church config cannot be used; the message names the file, church, and field (E37)."""


@dataclass(frozen=True)
class ConfiguredChurch:
    """A configured church with its adapter and validated options (plan Decision 1)."""

    church: Church
    adapter: Adapter
    options: BaseModel

    def make_source(self, client: httpx.AsyncClient, clock: Clock) -> SermonSource:
        """The adapter's source for this church."""
        return self.adapter.make_source(self.church, self.options, client, clock)


class _Entry(BaseModel):
    """One ``[churches.<slug>]`` table as written; unknown keys are rejected."""

    model_config = ConfigDict(extra="forbid")

    name: str
    url: str
    adapter: str
    options: dict[str, Any] = Field(default_factory=dict)


def is_valid_slug(slug: str) -> bool:
    """Lowercase letters and digits with single hyphens between words: ``grace-fellowship``.

    The slug becomes a file name (``catalog/<slug>.json``) and a bare TOML key.
    """
    return _SLUG.fullmatch(slug) is not None


def name_problem(name: str) -> str | None:
    """Why ``name`` cannot name a church (it names the library folder), or None if it can."""
    clean = sanitize_field(name)
    if not clean:
        return f"{name!r} has no characters a folder name can use"
    if clean != name:
        return f"{name!r} cannot be a folder name as written; try {clean!r}"
    return None


def base_url(text: str) -> str:
    """The church site's address without a trailing slash; ValueError if it is not one."""
    try:
        check_web_address(text, bare=True)
    except ValueError as exc:
        msg = f"{text!r} {exc}"
        raise ValueError(msg) from None
    return text.rstrip("/")


def _first_error(exc: ValidationError) -> tuple[str, str]:
    error = exc.errors()[0]
    return ".".join(str(part) for part in error["loc"]), error["msg"]


def _church(
    slug: str, raw: object, where: str, adapters: Mapping[str, Adapter]
) -> ConfiguredChurch:
    """Validate one entry; the first problem raises ConfigInvalid.

    Checks run in this order: slug, table shape, fields, adapter, adapter options, then name
    and url. So an unknown adapter or bad option is reported before a bad name or url.
    """
    if not is_valid_slug(slug):
        msg = (
            f"{where}: the slug must be lowercase letters and digits with single hyphens, "
            "e.g. grace-fellowship"
        )
        raise ConfigInvalid(msg)
    if not isinstance(raw, dict):
        msg = f"{where}: must be a table with name, url, and adapter"
        raise ConfigInvalid(msg)
    try:
        entry = _Entry.model_validate(raw)
    except ValidationError as exc:
        field, reason = _first_error(exc)
        msg = f"{where}.{field}: {reason}"
        raise ConfigInvalid(msg) from exc
    adapter = adapters.get(entry.adapter)
    if adapter is None:
        choices = ", ".join(adapters)
        msg = f"{where}.adapter: unknown adapter {entry.adapter!r}; choose from {choices}"
        raise ConfigInvalid(msg)
    try:
        options = adapter.options_model.model_validate(entry.options)
    except ValidationError as exc:
        field, reason = _first_error(exc)
        msg = f"{where}.options.{field}: {reason}"
        raise ConfigInvalid(msg) from exc
    problem = name_problem(entry.name)
    if problem is not None:
        msg = f"{where}.name: {problem}"
        raise ConfigInvalid(msg)
    try:
        url = base_url(entry.url)
    except ValueError as exc:
        msg = f"{where}.url: {exc}"
        raise ConfigInvalid(msg) from exc
    return ConfiguredChurch(Church(slug=slug, name=entry.name, base_url=url), adapter, options)


def parse_config(
    text: str, *, source: str, adapters: Mapping[str, Adapter] = ADAPTERS
) -> dict[str, ConfiguredChurch]:
    """Validate a whole church config; ConfigInvalid names the first problem (E37)."""
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        msg = f"{source}: not valid TOML: {exc}"
        raise ConfigInvalid(msg) from exc
    except RecursionError as exc:
        msg = f"{source}: not valid TOML: nested too deeply"
        raise ConfigInvalid(msg) from exc
    unknown = sorted(set(document) - {"churches"})
    if unknown:
        msg = (
            f"{source}: unknown top-level key {unknown[0]!r}; "
            "each church goes in a [churches.<slug>] table"
        )
        raise ConfigInvalid(msg)
    tables = document.get("churches", {})
    if not isinstance(tables, dict):
        msg = f"{source}: churches must be a table of [churches.<slug>] entries"
        raise ConfigInvalid(msg)
    churches: dict[str, ConfiguredChurch] = {}
    for slug, raw in tables.items():
        where = f"{source}: churches.{slug}"
        configured = _church(slug, raw, where, adapters)
        name = configured.church.name
        for other_slug, other in churches.items():
            if other.church.name.casefold() == name.casefold():
                msg = (
                    f"{where}.name: {name!r} is also churches.{other_slug}'s name; "
                    "each church needs its own library folder"
                )
                raise ConfigInvalid(msg)
        churches[slug] = configured
    return churches


def load_church_config(
    path: Path, adapters: Mapping[str, Adapter] = ADAPTERS
) -> dict[str, ConfiguredChurch]:
    """Read and validate ``path``: ConfigMissing (E36) if absent, ConfigInvalid (E37) if bad."""
    try:
        data = path.read_bytes()
    except FileNotFoundError as exc:
        msg = (
            f"{path} not found. Copy churches.example.toml to {path} and edit it, "
            "or run `sermons add <url>`."
        )
        raise ConfigMissing(msg) from exc
    except OSError as exc:
        msg = f"{path}: cannot be read ({exc})"
        raise ConfigInvalid(msg) from exc
    try:
        text = data.decode("utf-8-sig")  # Notepad may save with a BOM (plan Decision 12)
    except UnicodeDecodeError as exc:
        msg = f"{path}: not UTF-8 text ({exc})"
        raise ConfigInvalid(msg) from exc
    return parse_config(text, source=str(path), adapters=adapters)


def toml_string(text: str) -> str:
    """``text`` as a TOML basic string (plan Decision 15).

    TOML forbids raw control characters, U+007F included, inside a basic string.

    Args:
        text: Any text.

    Returns:
        The quoted, escaped string, ready to follow ``key =``.

    """
    out: list[str] = []
    for char in text:
        if char in '"\\':
            out.append("\\" + char)
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04X}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def _toml_value(value: object) -> str:
    if isinstance(value, bool):  # before int: bool is a subclass of int
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return toml_string(value)
    msg = f"cannot write a {type(value).__name__} option value to {CONFIG_FILENAME}"
    raise TypeError(msg)


def render_entry(slug: str, name: str, detection: Detection) -> str:
    """The ``[churches.<slug>]`` table for a detected church, ending in a newline.

    Only options that differ from their defaults are written, so an entry stays short and
    a church picks up a better default from a later version.

    Args:
        slug: The church's key in the file.
        name: Its display and folder name.
        detection: What the adapter recognized: adapter name, url, and options.

    Returns:
        The entry text.

    Raises:
        TypeError: An option value is not a ``str``, ``int``, or ``bool``.

    """
    lines = [
        f"[churches.{slug}]",
        f"name = {toml_string(name)}",
        f"url = {toml_string(detection.url)}",
        f"adapter = {toml_string(detection.adapter)}",
    ]
    options = detection.options.model_dump(mode="json", exclude_defaults=True)
    if options:
        lines += ["", f"[churches.{slug}.options]"]
        lines += [f"{key} = {_toml_value(value)}" for key, value in options.items()]
    return "\n".join(lines) + "\n"


def appended(original: bytes | None, entry: str) -> bytes:
    """``original`` with ``entry`` after one blank line, in the file's own line endings.

    Args:
        original: The file's current bytes, or None when it does not exist.
        entry: The text to add, with LF line endings.

    Returns:
        The bytes to write back.

    """
    if not original:
        return entry.encode("utf-8")
    newline = b"\r\n" if b"\r\n" in original else b"\n"
    body = entry.encode("utf-8").replace(b"\n", newline)
    separator = b"" if original.endswith(newline) else newline
    return original + separator + newline + body
