import httpx
import pytest
from pydantic import BaseModel, ValidationError

from sermon_crawler.sources.loud.source import LoudWordPressSource
from sermon_crawler.sources.registry import ADAPTERS
from tests.factories import CHURCH
from tests.fakes import FakeClock


def test_detection_order_is_loud_then_rock() -> None:
    assert list(ADAPTERS) == ["loud-wordpress", "rock-rms"]


def test_each_adapter_is_registered_under_its_own_name() -> None:
    assert all(name == adapter.name for name, adapter in ADAPTERS.items())


@pytest.mark.parametrize("name", list(ADAPTERS))
def test_each_options_model_rejects_unknown_keys(name: str) -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ADAPTERS[name].options_model.model_validate({"no_such_option": 1})


async def test_the_loud_adapter_makes_a_loud_source_for_the_church() -> None:
    adapter = ADAPTERS["loud-wordpress"]
    async with httpx.AsyncClient() as client:
        source = adapter.make_source(CHURCH, adapter.options_model(), client, FakeClock())
    assert isinstance(source, LoudWordPressSource)
    assert source.church is CHURCH


class _ForeignOptions(BaseModel):
    pass


@pytest.mark.parametrize("name", list(ADAPTERS))
async def test_each_adapter_refuses_another_adapters_options(name: str) -> None:
    adapter = ADAPTERS[name]
    async with httpx.AsyncClient() as client:
        with pytest.raises(TypeError, match="_ForeignOptions"):
            adapter.make_source(CHURCH, _ForeignOptions(), client, FakeClock())
