"""Step 4: download, tag, and file each resolved sermon (spec section 5)."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import httpx

from sermon_crawler.app.context import Resolution, RunContext
from sermon_crawler.config import DOWNLOAD_CONCURRENCY
from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.naming import PART_SUFFIX, FilenameTooLong
from sermon_crawler.domain.sermon import Sermon, SermonKey
from sermon_crawler.storage.downloader import DiskFull, DownloadRejected, download, is_disk_full
from sermon_crawler.storage.ledger import Ledger
from sermon_crawler.storage.tagger import TaggingFailed, write_tags

STAGE = "download"


class _Collision(Exception):
    """The target name belongs to, or is shared with, a different sermon (E18)."""


@dataclass(frozen=True)
class _Target:
    sermon: Sermon
    name: str
    audio_url: str


@dataclass
class _Queue:
    disk_full: bool = False


async def download_step(
    ctx: RunContext, sermons: Sequence[Sermon], resolutions: Mapping[SermonKey, Resolution]
) -> None:
    """Download every sermon resolved ``ok``; per-sermon failures are logged, not raised."""
    targets = _plan(ctx, sermons, resolutions)
    if not targets:
        return
    ctx.paths.church_dir.mkdir(parents=True, exist_ok=True)
    gate = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)
    queue = _Queue()
    ctx.downloads_started = True
    with Ledger(ctx.paths.ledger) as ledger:

        async def one(target: _Target) -> None:
            async with gate:
                await _guarded(ctx, ledger, queue, target)

        # A TaskGroup, not gather: if one download's own error handler fails (a full disk under
        # the run log), the others are cancelled before the ledger closes under them.
        async with asyncio.TaskGroup() as downloads:
            for target in targets:
                downloads.create_task(one(target))
    ctx.downloads_started = False  # finished: a later Ctrl+C has no partial downloads to remove


def _plan(
    ctx: RunContext, sermons: Sequence[Sermon], resolutions: Mapping[SermonKey, Resolution]
) -> list[_Target]:
    planned: list[_Target] = []
    for sermon in sermons:
        resolution = resolutions[sermon.key]
        if resolution.status != "ok" or resolution.audio_url is None:
            continue
        try:
            # every download is an mp3 until M4 detects the format from the bytes
            filename = ctx.filename_for(sermon, AudioFormat.MP3)
        except FilenameTooLong as exc:
            ctx.log.error(
                STAGE, "FilenameTooLong", str(exc), sermon_id=sermon.id, url=sermon.page_url
            )
            continue
        if filename.title_truncated:
            ctx.log.warning(
                STAGE,
                "title_truncated",
                f"title shortened to fit the path limit: {filename.name}",
                sermon_id=sermon.id,
                url=sermon.page_url,
            )
        planned.append(_Target(sermon, filename.name, resolution.audio_url))
    by_name: dict[str, list[_Target]] = defaultdict(list)
    for target in planned:
        by_name[target.name.casefold()].append(target)  # Windows names are case-insensitive
    unique: list[_Target] = []
    for group in by_name.values():
        if len(group) == 1:
            unique.extend(group)
            continue
        for target in group:
            ctx.log.error(
                STAGE,
                "filename_collision",
                f"{len(group)} sermons would be named {target.name!r}; none were written",
                sermon_id=target.sermon.id,
                url=target.sermon.page_url,
            )
    return unique


async def _guarded(ctx: RunContext, ledger: Ledger, queue: _Queue, target: _Target) -> None:
    sermon = target.sermon
    try:
        await _place(ctx, ledger, queue, target)
    except DiskFull as exc:
        _report_disk_full(ctx, queue, target, exc)
    except _Collision as exc:
        ctx.log.error(
            STAGE, "filename_collision", str(exc), sermon_id=sermon.id, url=sermon.page_url
        )
    except TaggingFailed as exc:
        if isinstance(exc.__cause__, OSError) and is_disk_full(exc.__cause__):
            _report_disk_full(ctx, queue, target, exc.__cause__)  # E21: a tag that grew
            return
        ctx.log.error("tag", "TaggingFailed", str(exc), sermon_id=sermon.id, url=sermon.page_url)
    except (httpx.HTTPError, DownloadRejected) as exc:
        ctx.log.error(
            STAGE,
            type(exc).__name__,
            str(exc) or type(exc).__name__,
            sermon_id=sermon.id,
            url=target.audio_url,
        )
    except Exception as exc:  # E32, including OSErrors such as a locked file on rename
        ctx.log.unexpected(STAGE, exc, sermon_id=sermon.id, url=target.audio_url)


def _report_disk_full(ctx: RunContext, queue: _Queue, target: _Target, exc: Exception) -> None:
    """Log the one E21 error per run and stop further downloads."""
    if queue.disk_full:
        return
    queue.disk_full = True
    ctx.log.error(
        STAGE,
        "disk_full",
        f"the disk is full; no further downloads this run ({exc})",
        sermon_id=target.sermon.id,
        url=target.audio_url,
    )


async def _place(ctx: RunContext, ledger: Ledger, queue: _Queue, target: _Target) -> None:
    sermon, name = target.sermon, target.name
    folder = ctx.paths.church_dir
    destination = folder / name
    record = ledger.download_record(sermon.key)
    if record is not None and record.filename == name and destination.exists():
        ctx.counters.skipped += 1
        return
    owner = ledger.owner_of(sermon.church.slug, name)
    if owner is not None and owner != sermon.key:
        msg = f"{name!r} already belongs to sermon {owner.sermon_id}"
        raise _Collision(msg)
    if record is not None and record.filename != name and (folder / record.filename).exists():
        previous = folder / record.filename
        if destination.exists() and not destination.samefile(previous):
            msg = f"cannot rename {record.filename!r} to {name!r}: that name is taken"
            raise _Collision(msg)
        write_tags(previous, sermon)
        previous.rename(destination)
        _record(ctx, ledger, target)
        ctx.counters.renamed += 1
        return
    if destination.exists():
        write_tags(destination, sermon)
        _record(ctx, ledger, target)
        ctx.counters.adopted += 1
        return
    if queue.disk_full:  # E21: nothing new is started once the disk is full
        return
    part = destination.with_name(f"{name}{PART_SUFFIX}")  # build_filename budgets for it
    await download(ctx.deps.client, target.audio_url, part, clock=ctx.deps.clock)
    try:
        write_tags(part, sermon)
        part.rename(destination)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    _record(ctx, ledger, target)
    ctx.counters.downloaded += 1


def _record(ctx: RunContext, ledger: Ledger, target: _Target) -> None:
    ledger.record_download(
        target.sermon.key,
        filename=target.name,
        audio_url=target.audio_url,
        downloaded_at=ctx.deps.clock.now(),
        audio_format=AudioFormat.MP3,  # M4 records the format detected from the bytes
    )
