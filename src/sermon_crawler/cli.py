"""Command-line entry point: ``sermons`` (spec section 5)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import httpx
import structlog

from sermon_crawler.app.add import AddRequest, add_church
from sermon_crawler.app.context import Deps, ExitCode, FetchOptions
from sermon_crawler.app.crashes import crashes_of
from sermon_crawler.app.run import run_fetch
from sermon_crawler.archive.credentials import KeysError, load_keys
from sermon_crawler.archive.wayback import Wayback
from sermon_crawler.clock import SystemClock
from sermon_crawler.config import HTTP_TIMEOUT_SECONDS, USER_AGENT, WAYBACK_TIMEOUT_SECONDS
from sermon_crawler.domain.bible import Book, book_from_name
from sermon_crawler.domain.filters import SermonFilter
from sermon_crawler.sources.church_config import (
    CONFIG_FILENAME,
    ConfigInvalid,
    ConfigMissing,
    ConfiguredChurch,
    load_church_config,
)
from sermon_crawler.sources.protocol import AdapterNotBuilt


def _iso_date(text: str) -> dt.date:
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        msg = f"{text!r} is not a date in YYYY-MM-DD form"
        raise argparse.ArgumentTypeError(msg) from None


def build_parser() -> argparse.ArgumentParser:
    """The ``sermons`` argument parser."""
    parser = argparse.ArgumentParser(
        prog="sermons", description="Download, tag, and index church sermon recordings."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(CONFIG_FILENAME),
        metavar="PATH",
        help=f"the church settings file (default: ./{CONFIG_FILENAME})",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("churches", help="list the churches in the settings file")
    add = commands.add_parser(
        "add", help="recognize a church's website and add it to the settings file"
    )
    add.add_argument("url", help="the church's website, e.g. https://grace.example.org")
    add.add_argument("--slug", help="its name on the command line (default: from the domain)")
    add.add_argument("--name", help="its display and folder name (default: from the website)")
    add.add_argument("--dry-run", action="store_true", help="print the entry; write nothing")
    fetch = commands.add_parser("fetch", help="download (or --index) the matching sermons")
    fetch.add_argument("--church", required=True, help="church slug; see `sermons churches`")
    fetch.add_argument(
        "--from", dest="date_from", type=_iso_date, metavar="YYYY-MM-DD", help="earliest date"
    )
    fetch.add_argument(
        "--to", dest="date_to", type=_iso_date, metavar="YYYY-MM-DD", help="latest date"
    )
    fetch.add_argument("--speaker", action="append", default=[], help="name substring; repeatable")
    fetch.add_argument("--series", action="append", default=[], help="name substring; repeatable")
    fetch.add_argument(
        "--book", action="append", default=[], help="e.g. Luke or '1 Cor'; repeatable"
    )
    fetch.add_argument("--out", type=Path, default=Path("sermons"), help="library folder")
    fetch.add_argument("--refresh", action="store_true", help="rebuild the catalog now")
    fetch.add_argument("--dry-run", action="store_true", help="list target filenames and stop")
    fetch.add_argument("--index", action="store_true", help="write index.csv; download nothing")
    fetch.add_argument(
        "--no-archive", action="store_true", help="save nothing to the Wayback Machine"
    )
    fetch.add_argument(
        "--archive-only",
        action="store_true",
        help="only save to the Wayback Machine; no download or index",
    )
    return parser


def _terms(parser: argparse.ArgumentParser, flag: str, values: list[str]) -> tuple[str, ...]:
    """Trim ``--speaker``/``--series`` values; a blank one is a usage error (spec E1)."""
    terms = tuple(value.strip() for value in values)
    if not all(terms):
        parser.error(f"{flag} needs a non-blank value")
    return terms


def parse_fetch_options(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    churches: Mapping[str, ConfiguredChurch],
) -> tuple[FetchOptions, ConfiguredChurch]:
    """Validate ``fetch`` arguments (spec E1, E38); ``parser.error`` exits with status 2."""
    configured = churches.get(args.church)
    if configured is None:
        if not churches:
            parser.error(_no_churches(args.config))
        parser.error(f"unknown church {args.church!r}; configured: {', '.join(sorted(churches))}")
    books: set[Book] = set()
    for name in args.book:
        book = book_from_name(name)
        if book is None:
            parser.error(f"unknown Bible book {name!r}")
        books.add(book)
    if args.date_from and args.date_to and args.date_from > args.date_to:
        parser.error("--from is later than --to")
    if args.archive_only and args.index:
        parser.error("--archive-only cannot be combined with --index")
    if args.archive_only and args.no_archive:
        parser.error("--archive-only with --no-archive leaves nothing to do")
    try:
        keys = load_keys(os.environ, Path(".env"))
    except KeysError as exc:
        parser.error(str(exc))
    options = FetchOptions(
        church=configured.church,
        sermon_filter=SermonFilter(
            date_from=args.date_from,
            date_to=args.date_to,
            speakers=_terms(parser, "--speaker", args.speaker),
            series=_terms(parser, "--series", args.series),
            books=frozenset(books),
        ),
        out_dir=args.out,
        refresh=args.refresh,
        dry_run=args.dry_run,
        index=args.index,
        archive=not args.no_archive,
        archive_only=args.archive_only,
        ia_keys=keys,
    )
    return options, configured


def configure_logging() -> None:
    """Key/value console logs on stderr (spec section 6)."""
    structlog.configure(
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer(),
        ],
    )


async def _fetch(options: FetchOptions, church: ConfiguredChurch) -> ExitCode:
    """Build real dependencies and run one fetch; tests replace this seam.

    Exactly one source is built per run, by the church's adapter, and shared through ``Deps``
    by catalog building and audio-URL resolution, so the per-source request cap holds for the
    whole run. The Wayback Machine gets a client of its own: CDX lookups need a longer timeout,
    and the Internet Archive keys travel only in that client's requests, never to a church's
    site.
    """
    clock = SystemClock()
    async with contextlib.AsyncExitStack() as stack:
        client = await stack.enter_async_context(_client(HTTP_TIMEOUT_SECONDS))
        wayback: Wayback | None = None
        if options.archive:
            archive_client = await stack.enter_async_context(_client(WAYBACK_TIMEOUT_SECONDS))
            wayback = Wayback(archive_client, clock, options.ia_keys)
        deps = Deps(
            source=church.make_source(client, clock),
            client=client,
            clock=clock,
            wayback=wayback,
        )
        return await run_fetch(options, deps, sys.stdout)


async def _add(request: AddRequest) -> ExitCode:
    """Build the real HTTP client and run ``sermons add``; tests replace this seam."""
    async with _client(HTTP_TIMEOUT_SECONDS) as client:
        return await add_church(request, client=client, clock=SystemClock(), out=sys.stdout)


def _crashed(event: str, exc: Exception) -> int:
    """Log an unhandled failure and print what each crashed step did; exit code 1."""
    structlog.get_logger().exception(event)
    for crash in crashes_of(exc):  # several steps can crash together: say what each did
        print(f"error: {type(crash).__name__}: {crash}", file=sys.stderr)
    return int(ExitCode.ERRORS)


def _client(timeout: float) -> httpx.AsyncClient:
    """An HTTP client with the ordinary browser User-Agent every request uses."""
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True
    )


def _no_churches(path: Path) -> str:
    """What both ``fetch`` and ``churches`` say when ``path`` configures no church."""
    return f"No churches are configured in {path}; run `sermons add <url>` to add one."


def _list_churches(churches: Mapping[str, ConfiguredChurch], path: Path) -> None:
    """Print one tab-separated line per configured church."""
    if not churches:
        print(_no_churches(path))
    for slug, configured in churches.items():
        church = configured.church
        print(f"{slug}\t{church.name}\t{church.base_url}\t{configured.adapter.name}")


def main(argv: Sequence[str] | None = None) -> int:
    """Run ``sermons``; return the process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "add":  # may create the config file (E36's remedy), so it loads none
        configure_logging()
        request = AddRequest(
            url=args.url,
            config_path=args.config,
            slug=args.slug,
            name=args.name,
            dry_run=args.dry_run,
        )
        try:
            return int(asyncio.run(_add(request)))
        except KeyboardInterrupt:
            return int(ExitCode.INTERRUPTED)
        except Exception as exc:  # SystemExit and the like are BaseExceptions and pass through
            return _crashed("add.crashed", exc)
    try:
        churches = load_church_config(args.config)
    except (ConfigMissing, ConfigInvalid) as exc:  # E36, E37: before any network call
        print(f"error: {exc}", file=sys.stderr)
        return int(ExitCode.USAGE)
    if args.command == "churches":
        _list_churches(churches, args.config)
        return int(ExitCode.OK)
    options, church = parse_fetch_options(parser, args, churches)
    configure_logging()
    try:
        return int(asyncio.run(_fetch(options, church)))
    except AdapterNotBuilt as exc:  # E55: raised building the source, before any request
        print(f"error: {exc}", file=sys.stderr)
        return int(ExitCode.USAGE)
    except KeyboardInterrupt:
        return int(ExitCode.INTERRUPTED)
    except Exception as exc:  # SystemExit and the like are BaseExceptions and pass through
        return _crashed("fetch.crashed", exc)
