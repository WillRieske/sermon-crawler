"""Step 3: find each matched sermon's mp3 URL (spec section 5)."""

from __future__ import annotations

import asyncio
import traceback
from collections.abc import Sequence

import httpx

from sermon_crawler.app.context import Resolution, RunContext
from sermon_crawler.domain.sermon import Sermon, SermonKey
from sermon_crawler.sources.protocol import NoAudio

STAGE = "resolve"


async def resolve_all(ctx: RunContext, sermons: Sequence[Sermon]) -> dict[SermonKey, Resolution]:
    """Resolve every sermon; failures are logged, never raised."""
    results = await asyncio.gather(*(_resolve_one(ctx, sermon) for sermon in sermons))
    return {sermon.key: result for sermon, result in zip(sermons, results, strict=True)}


async def _resolve_one(ctx: RunContext, sermon: Sermon) -> Resolution:
    try:
        url = await ctx.deps.source.resolve_audio_url(sermon)
    except NoAudio as exc:
        ctx.counters.no_audio += 1
        ctx.log.warning(STAGE, "no_audio", str(exc), sermon_id=sermon.id, url=sermon.page_url)
        return Resolution("no_audio")
    except httpx.HTTPError as exc:
        ctx.log.error(
            STAGE,
            type(exc).__name__,
            str(exc) or type(exc).__name__,
            sermon_id=sermon.id,
            url=sermon.page_url,
        )
        return Resolution("error")
    except Exception as exc:
        ctx.log.error(
            STAGE,
            type(exc).__name__,
            str(exc),
            sermon_id=sermon.id,
            url=sermon.page_url,
            traceback=traceback.format_exc(),
        )
        return Resolution("error")
    return Resolution("ok", url)
