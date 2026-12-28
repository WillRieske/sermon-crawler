"""The Loud WordPress adapter: WordPress sites running the Loud sermons plugin."""

from __future__ import annotations

import httpx
from pydantic import BaseModel

from sermon_crawler.clock import Clock
from sermon_crawler.domain.church import Church
from sermon_crawler.sources.loud.detect import detect
from sermon_crawler.sources.loud.options import NAME, LoudOptions
from sermon_crawler.sources.loud.source import LoudWordPressSource
from sermon_crawler.sources.protocol import Adapter, SermonSource


def make_source(
    church: Church, options: BaseModel, client: httpx.AsyncClient, clock: Clock
) -> SermonSource:
    """The Loud source for ``church``; Loud has no options to apply, but refuses foreign ones."""
    if not isinstance(options, LoudOptions):
        msg = f"{NAME} expects LoudOptions, not {type(options).__name__}"
        raise TypeError(msg)
    return LoudWordPressSource(church, client, clock)


ADAPTER = Adapter(name=NAME, options_model=LoudOptions, detect=detect, make_source=make_source)
