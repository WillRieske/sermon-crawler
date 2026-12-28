"""The Rock RMS stand-in: configurable now, fetchable from M4 (extension spec 5.1, E55)."""

import httpx
import pytest

from sermon_crawler.sources.protocol import AdapterNotBuilt, Homepage, NotDetected
from sermon_crawler.sources.registry import ADAPTERS
from sermon_crawler.sources.rock.options import RockOptions
from tests.factories import CHURCH
from tests.fakes import FakeClock

ROCK = ADAPTERS["rock-rms"]


def test_the_options_default_to_the_observed_site() -> None:
    options = RockOptions()
    assert options.listing_path == "/sermons"
    assert options.page_param == "Page"
    assert options.series_link == 'article.series h3 a[href*="/series/"]'
    assert options.sermon_item == ".item-details"
    assert options.item_link == 'h3 a[href*="/sermon/"]'
    assert options.item_speaker == "h4"
    assert options.item_meta == "small"
    assert options.audio_link == ".c-sermons__media a[href]"


def test_the_options_take_each_documented_key() -> None:
    options = RockOptions.model_validate({"listing_path": "/messages", "page_param": "p"})
    assert (options.listing_path, options.page_param) == ("/messages", "p")


async def test_detection_claims_no_site_and_sends_no_request() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected request to {request.url}")

    homepage = Homepage(url="https://grace2.example.org/", html="<html></html>")
    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
        result = await ROCK.detect(homepage, client, FakeClock())
    assert result == NotDetected("rock-rms", "not checked: Rock RMS support arrives in M4")


async def test_e55_making_a_source_raises_adapter_not_built_naming_the_milestone() -> None:
    async with httpx.AsyncClient() as client:
        with pytest.raises(AdapterNotBuilt, match=r"rock-rms .*M4"):
            ROCK.make_source(CHURCH, RockOptions(), client, FakeClock())
