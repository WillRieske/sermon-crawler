"""The Rock RMS adapter, as a stand-in until M4 builds it (extension spec section 5.1).

Registering it now lets a ``churches.toml`` that names a Rock church load, so the other
churches stay fetchable and the leak guard can watch the Rock church's name. Detection never
claims a site, and fetching a Rock church stops with E55.
"""

from __future__ import annotations

import httpx
from pydantic import BaseModel

from sermon_crawler.clock import Clock
from sermon_crawler.domain.church import Church
from sermon_crawler.sources.protocol import (
    Adapter,
    AdapterNotBuilt,
    Detection,
    Homepage,
    NotDetected,
    SermonSource,
)
from sermon_crawler.sources.rock.options import NAME, RockOptions

MILESTONE = "M4"


async def detect(
    homepage: Homepage, client: httpx.AsyncClient, clock: Clock
) -> Detection | NotDetected:
    """Never a match, and no request.

    A detection would let ``sermons add`` write an entry that cannot fetch.
    """
    return NotDetected(NAME, f"not checked: Rock RMS support arrives in {MILESTONE}")


def make_source(
    church: Church, options: BaseModel, client: httpx.AsyncClient, clock: Clock
) -> SermonSource:
    """Refuse foreign options like every adapter, then raise AdapterNotBuilt (E55)."""
    if not isinstance(options, RockOptions):
        msg = f"{NAME} expects RockOptions, not {type(options).__name__}"
        raise TypeError(msg)
    msg = (
        f"{church.slug}: the {NAME} adapter is not built yet; "
        f"Rock RMS sites can be fetched from {MILESTONE}"
    )
    raise AdapterNotBuilt(msg)


ADAPTER = Adapter(name=NAME, options_model=RockOptions, detect=detect, make_source=make_source)
