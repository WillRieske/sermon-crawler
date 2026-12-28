"""``sermons add`` (extension spec section 4.3; E39-E42)."""

from __future__ import annotations

import io
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, Field

import sermon_crawler.app.add as add_module
from sermon_crawler.app.add import AddRequest, add_church
from sermon_crawler.app.context import ExitCode
from sermon_crawler.clock import Clock
from sermon_crawler.domain.church import Church
from sermon_crawler.sources.church_config import load_church_config
from sermon_crawler.sources.protocol import (
    Adapter,
    Detection,
    Homepage,
    NotDetected,
    SermonSource,
)
from sermon_crawler.sources.registry import ADAPTERS
from sermon_crawler.storage.atomic import write_atomic_bytes
from tests.fakes import FakeClock

HOMEPAGE = (
    '<html><head><meta property="og:site_name" content="Grace Fellowship">'
    "<title>Home | Grace Fellowship</title></head><body></body></html>"
)
GRACE_ENTRY = (
    "[churches.grace]\n"
    'name = "Grace Fellowship"\n'
    'url = "https://grace.example.org"\n'
    'adapter = "loud-wordpress"\n'
)


@dataclass
class Site:
    """A church website: a homepage, plus the Loud REST endpoint while ``loud`` is True."""

    loud: bool = True
    reachable: bool = True
    redirect_to: str | None = None
    requests: list[str] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        if not self.reachable:
            raise httpx.ConnectError("refused", request=request)
        if self.redirect_to is not None and request.url.host == "grace.example.org":
            return httpx.Response(302, headers={"Location": self.redirect_to})
        if request.url.path == "/":
            return httpx.Response(200, text=HOMEPAGE)
        if request.url.path == "/wp-json/wp/v2/loud_sermon" and self.loud:
            return httpx.Response(200, json=[])
        return httpx.Response(404)


@dataclass(frozen=True)
class Added:
    code: ExitCode
    output: str


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    listing_path: str = "/sermons"
    page_size: int = Field(default=10, ge=1)


def fake_adapter(
    name: str, calls: list[str], *, detects: bool, options: BaseModel | None = None
) -> Adapter:
    async def detect(
        homepage: Homepage, client: httpx.AsyncClient, clock: Clock
    ) -> Detection | NotDetected:
        calls.append(name)
        if not detects:
            return NotDetected(name, "not this one")
        return Detection(adapter=name, url=homepage.origin, options=options or Options())

    def make_source(
        church: Church, opts: BaseModel, client: httpx.AsyncClient, clock: Clock
    ) -> SermonSource:
        raise AssertionError("add never builds a source")

    return Adapter(name=name, options_model=Options, detect=detect, make_source=make_source)


def broken_adapters() -> dict[str, Adapter]:
    """An adapter whose proposal passes ``add``'s checks but fails when the file reloads."""
    # model_construct skips validation, so this proposal fails only when the file reloads.
    broken = Options.model_construct(page_size=0)
    return {"loud-wordpress": fake_adapter("loud-wordpress", [], detects=True, options=broken)}


async def add(
    site: Site,
    config: Path,
    *,
    adapters: Mapping[str, Adapter] = ADAPTERS,
    url: str = "grace.example.org",
    **fields: Any,
) -> Added:
    out = io.StringIO()
    transport = httpx.MockTransport(site.handler)
    async with httpx.AsyncClient(transport=transport, follow_redirects=True) as client:
        code = await add_church(
            AddRequest(url=url, config_path=config, **fields),
            client=client,
            clock=FakeClock(),
            out=out,
            adapters=adapters,
        )
    return Added(code, out.getvalue())


@pytest.fixture
def config(tmp_path: Path) -> Path:
    return tmp_path / "churches.toml"


async def test_a_loud_site_is_added_with_a_proposed_slug_and_name(config: Path) -> None:
    added = await add(Site(), config)
    assert added.code is ExitCode.OK, added.output
    assert config.read_text(encoding="utf-8") == GRACE_ENTRY
    assert "sermons fetch --church grace" in added.output
    [(slug, configured)] = load_church_config(config).items()
    assert (slug, configured.adapter.name) == ("grace", "loud-wordpress")


async def test_slug_and_name_can_be_overridden(config: Path) -> None:
    added = await add(Site(), config, slug="grace-fellowship", name="Grace Downtown")
    assert added.code is ExitCode.OK, added.output
    assert load_church_config(config)["grace-fellowship"].church.name == "Grace Downtown"


async def test_a_dry_run_prints_the_entry_and_writes_nothing(config: Path) -> None:
    added = await add(Site(), config, dry_run=True)
    assert added.code is ExitCode.OK
    assert GRACE_ENTRY in added.output
    assert "nothing was written" in added.output
    assert not config.exists()


async def test_appending_keeps_the_users_comments_and_line_endings(config: Path) -> None:
    original = (
        b"# my churches\r\n"
        b"[churches.other]\r\n"
        b'name = "Other Church"\r\n'
        b'url = "https://other.example.org"\r\n'
        b'adapter = "loud-wordpress"  # keep this comment\r\n'
    )
    config.write_bytes(original)
    added = await add(Site(), config)
    assert added.code is ExitCode.OK, added.output
    data = config.read_bytes()
    assert data.startswith(original)
    assert data[len(original) :] == b"\r\n" + GRACE_ENTRY.replace("\n", "\r\n").encode()
    assert list(load_church_config(config)) == ["other", "grace"]


async def test_detection_runs_in_registry_order_and_stops_at_the_first_match(
    config: Path,
) -> None:
    calls: list[str] = []
    adapters = {
        "first": fake_adapter("first", calls, detects=False),
        "second": fake_adapter("second", calls, detects=True),
        "third": fake_adapter("third", calls, detects=True),
    }
    added = await add(Site(), config, adapters=adapters, dry_run=True)
    assert added.code is ExitCode.OK
    assert calls == ["first", "second"]
    assert 'adapter = "second"' in added.output


async def test_detected_options_are_written_and_load_back(config: Path) -> None:
    detected = Options(listing_path="/talks")
    adapters = {"second": fake_adapter("second", [], detects=True, options=detected)}
    added = await add(Site(), config, adapters=adapters)
    assert added.code is ExitCode.OK, added.output
    text = config.read_text(encoding="utf-8")
    assert text.endswith('\n\n[churches.grace.options]\nlisting_path = "/talks"\n')
    assert load_church_config(config, adapters)["grace"].options == detected


async def test_an_invalid_existing_config_exits_2_before_any_request(config: Path) -> None:
    config.write_text("[churches.grace\n", encoding="utf-8")
    site = Site()
    added = await add(site, config)
    assert added.code is ExitCode.USAGE
    assert "not valid TOML" in added.output
    assert site.requests == []


@pytest.mark.parametrize(
    "fields",
    [
        {"slug": "Grace!"},
        {"name": "Grace: Fellowship"},
        {"url": "not a web address"},
        {"url": "grace.example.org:http"},
        {"url": "https://u:hunter2@grace.example.org"},
        {"url": "xn--a.org"},
    ],
)
async def test_a_bad_slug_name_or_url_exits_2_before_any_request(
    config: Path, fields: dict[str, Any]
) -> None:
    site = Site()
    added = await add(site, config, **fields)
    assert added.code is ExitCode.USAGE
    assert site.requests == []
    assert not config.exists()


async def test_e39_an_unreachable_site_exits_1_and_writes_nothing(config: Path) -> None:
    added = await add(Site(reachable=False), config)
    assert added.code is ExitCode.ERRORS
    assert "Could not reach https://grace.example.org" in added.output
    assert not config.exists()


async def test_e40_an_unrecognized_site_exits_1_listing_each_check(config: Path) -> None:
    adapters = {
        "first": fake_adapter("first", [], detects=False),
        "second": fake_adapter("second", [], detects=False),
    }
    added = await add(Site(), config, adapters=adapters)
    assert added.code is ExitCode.ERRORS
    assert "  first: not this one" in added.output
    assert "  second: not this one" in added.output
    assert not config.exists()


async def test_e40_a_site_without_the_loud_plugin_names_the_failed_probe(config: Path) -> None:
    added = await add(Site(loud=False), config)
    assert added.code is ExitCode.ERRORS
    assert (
        "loud-wordpress: GET /wp-json/wp/v2/loud_sermon?per_page=1 answered HTTP 404"
        in added.output
    )


async def test_e41_a_slug_already_configured_exits_2_and_leaves_the_file_alone(
    config: Path,
) -> None:
    original = GRACE_ENTRY.replace("Grace Fellowship", "Grace Old").encode()
    config.write_bytes(original)
    added = await add(Site(), config)
    assert added.code is ExitCode.USAGE
    assert "--slug" in added.output
    assert config.read_bytes() == original


async def test_e42_an_entry_that_breaks_the_file_is_rolled_back_byte_for_byte(
    config: Path,
) -> None:
    original = (
        b"# keep me\n"
        b"[churches.first]\n"
        b'name = "Other Church"\n'
        b'url = "https://first.example.org"\n'
        b'adapter = "loud-wordpress"\n'
    )
    config.write_bytes(original)
    added = await add(Site(), config, adapters=broken_adapters())
    assert added.code is ExitCode.ERRORS
    assert "restored" in added.output
    assert config.read_bytes() == original


async def test_e42_rolling_back_a_file_that_add_created_removes_it(config: Path) -> None:
    added = await add(Site(), config, adapters=broken_adapters())
    assert added.code is ExitCode.ERRORS
    assert "restored" in added.output
    assert not config.exists()


async def test_e41_a_taken_slug_given_with_slug_exits_2_before_any_request(config: Path) -> None:
    config.write_bytes(GRACE_ENTRY.encode())
    site = Site()
    added = await add(site, config, slug="grace")
    assert added.code is ExitCode.USAGE
    assert "already has a church with the slug 'grace'" in added.output
    assert site.requests == []
    assert config.read_bytes() == GRACE_ENTRY.encode()


async def test_a_dry_run_with_a_taken_proposed_slug_says_a_real_run_would_refuse(
    config: Path,
) -> None:
    original = GRACE_ENTRY.replace("Grace Fellowship", "Grace Old").encode()
    config.write_bytes(original)
    added = await add(Site(), config, dry_run=True)
    assert added.code is ExitCode.OK
    assert "a real run would refuse this entry" in added.output
    assert "pick another with --slug" in added.output
    assert config.read_bytes() == original


async def test_e42_rolls_back_a_bom_and_crlf_file_byte_for_byte(config: Path) -> None:
    original = (
        b"\xef\xbb\xbf# keep me\r\n"
        b"[churches.first]\r\n"
        b'name = "Other Church"\r\n'
        b'url = "https://first.example.org"\r\n'
        b'adapter = "loud-wordpress"\r\n'
    )
    config.write_bytes(original)
    added = await add(Site(), config, adapters=broken_adapters())
    assert added.code is ExitCode.ERRORS
    assert "restored" in added.output
    assert config.read_bytes() == original


async def test_e42_a_failed_restore_says_the_file_still_holds_the_broken_entry(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = (
        b"[churches.first]\n"
        b'name = "Other Church"\n'
        b'url = "https://first.example.org"\n'
        b'adapter = "loud-wordpress"\n'
    )
    config.write_bytes(original)
    real_write = write_atomic_bytes
    writes: list[bytes] = []

    def write_then_fail(path: Path, data: bytes) -> None:
        writes.append(data)
        if len(writes) > 1:
            raise PermissionError("locked by another program")
        real_write(path, data)

    monkeypatch.setattr(add_module, "write_atomic_bytes", write_then_fail)
    added = await add(Site(), config, adapters=broken_adapters())
    assert added.code is ExitCode.ERRORS
    assert "restoring it failed (locked by another program)" in added.output
    assert "still holds the broken entry for 'grace'" in added.output
    assert "was restored" not in added.output


async def test_a_redirect_carrying_credentials_never_reaches_the_saved_url(config: Path) -> None:
    site = Site(redirect_to="https://u:secret@other.example.net/")
    added = await add(site, config)
    saved = config.read_text(encoding="utf-8")
    assert "secret" not in saved
    assert "secret" not in added.output
    assert 'url = "https://other.example.net"' in saved


async def test_a_redirect_to_plain_http_is_called_out_before_writing(config: Path) -> None:
    added = await add(Site(redirect_to="http://other.example.net/"), config)
    assert "Warning: https://grace.example.org redirects to plain http" in added.output


async def test_a_redirect_to_another_host_is_noted(config: Path) -> None:
    added = await add(Site(redirect_to="https://other.example.net/"), config)
    assert "redirects to a different site, https://other.example.net" in added.output


async def test_a_redirect_that_only_adds_www_is_not_noted(config: Path) -> None:
    added = await add(Site(redirect_to="https://www.grace.example.org/"), config)
    assert "redirects" not in added.output


async def test_a_name_that_matches_an_existing_church_exits_2_before_any_request(
    config: Path,
) -> None:
    config.write_text(GRACE_ENTRY.replace("[churches.grace]", "[churches.old]"), encoding="utf-8")
    site = Site()
    added = await add(site, config, slug="new", name="GRACE fellowship")
    assert added.code is ExitCode.USAGE
    assert "pick another with --name" in added.output
    assert site.requests == []


async def test_a_proposed_name_that_matches_an_existing_church_is_refused_before_writing(
    config: Path,
) -> None:
    original = GRACE_ENTRY.replace("[churches.grace]", "[churches.old]")
    config.write_text(original, encoding="utf-8")
    added = await add(Site(), config, slug="new")
    assert added.code is ExitCode.USAGE
    assert "pick another with --name" in added.output
    assert config.read_text(encoding="utf-8") == original


async def test_a_dry_run_notes_a_taken_proposed_name(config: Path) -> None:
    config.write_text(GRACE_ENTRY.replace("[churches.grace]", "[churches.old]"), encoding="utf-8")
    added = await add(Site(), config, slug="new", dry_run=True)
    assert added.code is ExitCode.OK
    assert "a real run would refuse this entry" in added.output


async def test_a_name_with_a_lone_surrogate_exits_2_not_a_crash(config: Path) -> None:
    site = Site()
    added = await add(site, config, name="Grace" + chr(0xD800))
    assert added.code is ExitCode.USAGE
    assert site.requests == []
