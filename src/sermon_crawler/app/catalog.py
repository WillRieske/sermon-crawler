"""Step 1: the catalog, from cache or freshly built (spec section 5)."""

from __future__ import annotations

from sermon_crawler.app.context import RunContext
from sermon_crawler.domain.sermon import Sermon
from sermon_crawler.sources.protocol import CatalogUnavailable
from sermon_crawler.storage.catalog_cache import (
    CachedCatalog,
    CacheInvalid,
    is_usable,
    load_catalog,
    save_catalog,
)

STAGE = "catalog"


async def load_catalog_for_run(ctx: RunContext) -> tuple[Sermon, ...] | None:
    """Return the catalog, or None when it cannot be had at all (E8)."""
    church = ctx.options.church
    path = ctx.paths.catalog
    now = ctx.deps.clock.now()
    cached: CachedCatalog | None = None
    try:
        cached = load_catalog(path, church)
    except CacheInvalid as exc:
        ctx.log.warning(STAGE, "catalog_cache_invalid", f"ignored the catalog cache: {exc}")
    if cached is not None and is_usable(cached, now=now, refresh=ctx.options.refresh):
        return cached.sermons
    try:
        build = await ctx.deps.source.build_catalog(ctx.log)
    except CatalogUnavailable as exc:
        if cached is not None:
            ctx.log.warning(
                STAGE,
                "catalog_stale",
                f"the site's API failed ({exc}); using the cached catalog from "
                f"{cached.built_at.isoformat()}",
            )
            return cached.sermons
        ctx.log.error(
            STAGE, "catalog_unavailable", f"the site's API failed and nothing is cached: {exc}"
        )
        return None
    save_catalog(path, church, build.sermons, built_at=now, complete=build.complete)
    return build.sermons
