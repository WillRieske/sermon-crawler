"""``sermons add``: recognize a church's website and write its settings entry (ext spec 4.3)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO
from urllib.parse import SplitResult, urlsplit

import httpx

from sermon_crawler.app.context import ExitCode
from sermon_crawler.clock import Clock
from sermon_crawler.sources.church_config import (
    ConfigInvalid,
    ConfigMissing,
    ConfiguredChurch,
    appended,
    is_valid_slug,
    load_church_config,
    name_problem,
    render_entry,
)
from sermon_crawler.sources.homepage import (
    fetch_homepage,
    normalize_url,
    propose_name,
    propose_slug,
)
from sermon_crawler.sources.protocol import Adapter, Detection, Homepage, NotDetected
from sermon_crawler.sources.registry import ADAPTERS
from sermon_crawler.storage.atomic import write_atomic_bytes


@dataclass(frozen=True)
class AddRequest:
    """What ``sermons add`` was asked to do."""

    url: str
    config_path: Path
    slug: str | None = None
    name: str | None = None
    dry_run: bool = False


async def add_church(
    request: AddRequest,
    *,
    client: httpx.AsyncClient,
    clock: Clock,
    out: TextIO,
    adapters: Mapping[str, Adapter] = ADAPTERS,
) -> ExitCode:
    """Detect the site's platform, print its entry, and append it to the config (E39-E42).

    Args:
        request: The address and options given on the command line.
        client: The HTTP client used for the homepage and the detectors' probes.
        clock: Used by the retrying requests.
        out: Where the report goes.
        adapters: The adapters to try, in order.

    Returns:
        OK when the entry was printed (and written, unless a dry run); USAGE for a bad
        argument or config or a taken slug; ERRORS when the site is unreachable or
        unrecognized, or the new entry broke the file.

    """

    def say(line: str) -> None:
        print(line, file=out)

    path = request.config_path
    try:  # everything that needs no network first, as fetch does (E1, E37)
        existing = load_church_config(path, adapters) if path.exists() else {}
        url = normalize_url(request.url)
        _check_overrides(request, existing)
    except (ConfigInvalid, ValueError) as exc:
        say(f"error: {exc}")
        return ExitCode.USAGE
    if request.slug in existing:  # E41, known before any request when --slug names it
        say(f"error: {_slug_taken(path, request.slug)}")
        return ExitCode.USAGE
    try:
        homepage = await fetch_homepage(url, client, clock)
    except httpx.HTTPError as exc:  # E39
        say(f"Could not reach {url}: {type(exc).__name__}: {exc}")
        return ExitCode.ERRORS
    notice = _redirect_notice(url, homepage.url)
    if notice is not None:
        say(notice)
    detection, rejections = await _detect(homepage, client, clock, adapters)
    if detection is None:  # E40
        say(f"No supported platform was recognized at {homepage.url}:")
        for rejection in rejections:
            say(f"  {rejection.adapter}: {rejection.reason}")
        return ExitCode.ERRORS
    slug = request.slug or propose_slug(detection.url)
    name = request.name or propose_name(homepage)
    entry = render_entry(slug, name, detection)
    say(f"Recognized a {detection.adapter} site. Its entry for {path}:")
    say("")
    out.write(entry)
    say("")
    if request.dry_run:
        if slug in existing:
            say(f"Note: a real run would refuse this entry: {_slug_taken(path, slug)}")
        if (owner := _name_owner(name, existing)) is not None:
            say(f"Note: a real run would refuse this entry: {_name_taken(path, name, owner)}")
        say("Dry run: nothing was written.")
        return ExitCode.OK
    if slug in existing:  # E41
        say(f"error: {_slug_taken(path, slug)}")
        return ExitCode.USAGE
    if (owner := _name_owner(name, existing)) is not None:
        say(f"error: {_name_taken(path, name, owner)}")
        return ExitCode.USAGE
    return _append(path, entry, slug, adapters, say)


def _redirect_notice(typed: str, final: str) -> str | None:
    """A line to show when the site sent us to another host or another scheme, else None."""
    typed_parts, final_parts = urlsplit(typed), urlsplit(final)

    def host(parts: SplitResult) -> str:
        return (parts.hostname or "").removeprefix("www.")

    if typed_parts.scheme == "https" and final_parts.scheme == "http":
        return (
            f"Warning: {typed} redirects to plain http ({final_parts.scheme}://{host(final_parts)})"
        )
    if host(typed_parts) != host(final_parts):
        return f"Note: {typed} redirects to a different site, {final_parts.scheme}://{host(final_parts)}"
    return None


def _slug_taken(path: Path, slug: str) -> str:
    return f"{path} already has a church with the slug {slug!r}; pick another with --slug"


def _name_owner(name: str, existing: Mapping[str, ConfiguredChurch]) -> str | None:
    """The slug of the church already using ``name`` (ignoring case), as the config forbids."""
    for slug, configured in existing.items():
        if configured.church.name.casefold() == name.casefold():
            return slug
    return None


def _name_taken(path: Path, name: str, owner: str) -> str:
    return (
        f"{path} already has a church named {name!r} (churches.{owner}); each church needs its "
        "own library folder, so pick another with --name"
    )


def _check_overrides(request: AddRequest, existing: Mapping[str, ConfiguredChurch]) -> None:
    """``--slug`` and ``--name`` follow the config's own rules (plan Decision 11)."""
    if request.slug is not None and not is_valid_slug(request.slug):
        msg = f"--slug {request.slug!r} must be lowercase letters and digits with single hyphens"
        raise ValueError(msg)
    if request.name is not None:
        problem = name_problem(request.name)
        if problem is not None:
            msg = f"--name {problem}"
            raise ValueError(msg)
        if (owner := _name_owner(request.name, existing)) is not None:
            raise ValueError(_name_taken(request.config_path, request.name, owner))


async def _detect(
    homepage: Homepage,
    client: httpx.AsyncClient,
    clock: Clock,
    adapters: Mapping[str, Adapter],
) -> tuple[Detection | None, list[NotDetected]]:
    """The first adapter, in registry order, whose detector recognizes the site."""
    rejections: list[NotDetected] = []
    for adapter in adapters.values():
        result = await adapter.detect(homepage, client, clock)
        if isinstance(result, Detection):
            return result, rejections
        rejections.append(result)
    return None, rejections


def _append(
    path: Path,
    entry: str,
    slug: str,
    adapters: Mapping[str, Adapter],
    say: Callable[[str], None],
) -> ExitCode:
    """Append ``entry`` as text, keeping the user's comments; undo it if the file breaks (E42)."""
    original = path.read_bytes() if path.exists() else None
    write_atomic_bytes(path, appended(original, entry))
    try:
        load_church_config(path, adapters)
    except (ConfigInvalid, ConfigMissing) as exc:
        try:
            if original is None:
                path.unlink(missing_ok=True)
            else:
                write_atomic_bytes(path, original)
        except OSError as restore_error:
            say(
                f"error: the new entry made {path} invalid ({exc}), and restoring it failed "
                f"({restore_error}), so {path} still holds the broken entry for {slug!r}; "
                "remove that entry by hand"
            )
            return ExitCode.ERRORS
        say(f"error: the new entry made {path} invalid, so it was restored as it was: {exc}")
        return ExitCode.ERRORS
    say(f"Added {slug} to {path}. Download its sermons with: sermons fetch --church {slug}")
    return ExitCode.OK
