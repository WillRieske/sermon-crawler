import asyncio
import datetime as dt
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from sermon_crawler.config import SITE_CONCURRENCY
from sermon_crawler.domain.bible import Book
from sermon_crawler.domain.sermon import Speaker
from sermon_crawler.issues import IssueLog
from sermon_crawler.sources.loud import pages as loud_html
from sermon_crawler.sources.loud import source as loud_wordpress
from sermon_crawler.sources.loud.api import SERMON_FIELDS, TERM_FIELDS, ApiSermon
from sermon_crawler.sources.loud.source import LoudWordPressSource
from sermon_crawler.sources.protocol import CatalogBuild, CatalogUnavailable, NoAudio
from tests.factories import CHURCH, SERIES_ONE, make_sermon
from tests.fakes import FakeClock, RecordingIssueLog
from tests.sources.site_fake import BASE, SiteFake, series_page_html, standard_site

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


async def build(site: SiteFake, *, page_size: int = 100) -> tuple[CatalogBuild, RecordingIssueLog]:
    log = RecordingIssueLog()
    async with site.client() as client:
        source = LoudWordPressSource(CHURCH, client, FakeClock(), page_size=page_size)
        result = await source.build_catalog(log)
    return result, log


async def test_builds_the_catalog_with_preached_dates_and_positions() -> None:
    result, log = await build(standard_site())
    assert log.issues == []
    assert result.complete is True
    assert [s.slug for s in result.sermons] == [
        "example-sermon-fifty",
        "example-sermon-twenty",
        "example-sermon-thirty-six",
    ]
    by_slug = {s.slug: s for s in result.sermons}
    light = by_slug["example-sermon-thirty-six"]
    assert light.date == dt.date(2025, 9, 28)  # the series page, not the API's 09-29 publish date
    assert light.published == dt.datetime(2025, 9, 29, 9, 0)
    assert (light.position, light.series_size) == (2, 2)
    assert by_slug["example-sermon-twenty"].position == 1
    assert light.speaker == Speaker(id="31", name="Example Pastor E", slug="example-pastor-e")
    assert light.id == "10002"
    assert light.series is not None
    assert light.series.id == "501"
    assert light.series.url == f"{BASE}/sermons/series/example-series-one/"
    assert light.passages[0].book is Book.JOHN
    assert light.page_url == f"{BASE}/sermons/example-sermon-thirty-six/"
    assert by_slug["example-sermon-fifty"].title == "Example \u2013 Sermon Fifty"


async def test_follows_api_pagination() -> None:
    site = standard_site()
    result, _ = await build(site, page_size=1)
    assert sorted(s.id for s in result.sermons) == ["10002", "10500", "9000"]
    sermon_queries = [query for endpoint, query in site.api_queries if endpoint == "loud_sermon"]
    assert [query["page"] for query in sermon_queries] == ["1", "2", "3"]
    assert {query["per_page"] for query in sermon_queries} == {"1"}


async def test_limits_each_api_response_with_the_fields_parameter() -> None:
    site = standard_site()
    await build(site)
    fields = {endpoint: query.get("_fields") for endpoint, query in site.api_queries}
    assert fields == {
        "loud_sermon": SERMON_FIELDS,
        "loud_sermon_series": TERM_FIELDS,
        "loud_sermon_speaker": TERM_FIELDS,
        "loud_sermon_passage": TERM_FIELDS,
    }


@pytest.mark.parametrize("reject_out_of_range", [False, True], ids=["empty page", "HTTP 400"])
async def test_without_a_total_pages_header_it_keeps_paging_to_the_end(
    reject_out_of_range: bool,
) -> None:
    site = standard_site()
    site.send_total_pages = False
    site.reject_out_of_range = reject_out_of_range
    result, log = await build(site, page_size=1)
    assert sorted(s.id for s in result.sermons) == ["10002", "10500", "9000"]
    assert result.complete is True
    assert log.issues == []


async def test_without_a_total_pages_header_a_short_page_ends_the_paging() -> None:
    site = standard_site()
    site.send_total_pages = False
    site.reject_out_of_range = True  # a request past the short last page would fail the build
    result, _ = await build(site, page_size=2)
    assert len(result.sermons) == 3
    sermon_pages = [q["page"] for endpoint, q in site.api_queries if endpoint == "loud_sermon"]
    assert sermon_pages == ["1", "2"]


async def test_keeps_exactly_the_site_concurrency_cap_of_requests_in_flight() -> None:
    site = SiteFake()
    count = SITE_CONCURRENCY + 2  # more series pages than the cap allows at once
    for n in range(count):
        site.add_term("loud_sermon_series", 700 + n, f"Series {n}", f"series-{n}", "series")
        site.add_sermon(
            800 + n,
            f"sermon-{n}",
            f"Sermon {n}",
            "2026-01-04T09:00:00",
            series=[700 + n],
            speaker=[],
            passage=[],
        )
        site.list_series(f"series-{n}", [(f"sermon-{n}", "January 4, 2026")])
    site.hold = count  # parked requests wait for all of them, so only the cap limits overlap
    result, log = await build(site)
    assert log.issues == []
    assert len(result.sermons) == count
    # Equality catches both a missing or per-call semaphore (count) and a too-tight one (1).
    assert site.max_in_flight == SITE_CONCURRENCY


async def test_resolves_the_mp3_url_without_the_cache_buster() -> None:
    site = standard_site()
    site.set_sermon_page("example-sermon-thirty-six", audio="https://cdn.example/light.mp3")
    async with site.client() as client:
        source = LoudWordPressSource(CHURCH, client, FakeClock())
        assert await source.resolve_audio_url(make_sermon()) == "https://cdn.example/light.mp3"


async def test_page_without_audio_raises_no_audio() -> None:
    site = standard_site()
    site.set_sermon_page("example-sermon-thirty-six", date="September 28, 2025")
    async with site.client() as client:
        source = LoudWordPressSource(CHURCH, client, FakeClock())
        with pytest.raises(NoAudio):
            await source.resolve_audio_url(make_sermon())


async def test_e8_api_failure_raises_catalog_unavailable() -> None:
    site = standard_site()
    site.fail(f"{BASE}/wp-json/wp/v2/loud_sermon", 500)
    with pytest.raises(CatalogUnavailable):
        await build(site)


def _answer_200(body: str, content_type: str) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _request: httpx.Response(200, text=body, headers={"Content-Type": content_type})


def _break_page_two(request: httpx.Request) -> httpx.Response:
    if request.url.params["page"] == "2":
        return httpx.Response(404)
    return httpx.Response(200, json=[], headers={"X-WP-TotalPages": "2"})


@pytest.mark.parametrize(
    "answer",
    [
        _answer_200("<html>Just a moment...</html>", "text/html"),
        _answer_200('{"code": "rest_forbidden"}', "application/json"),
        _break_page_two,
        lambda _request: httpx.Response(200, json=[], headers={"X-WP-TotalPages": "abc"}),
    ],
    ids=["HTML body", "JSON object", "404 on page 2", "bad X-WP-TotalPages"],
)
async def test_e8_a_200_that_is_not_a_catalog_raises_catalog_unavailable(
    answer: Callable[[httpx.Request], httpx.Response],
) -> None:
    site = standard_site()
    site.overrides[f"{BASE}/wp-json/wp/v2/loud_sermon"] = answer
    with pytest.raises(CatalogUnavailable):
        await build(site, page_size=1)


async def test_e8_a_headerless_api_that_repeats_its_page_raises_catalog_unavailable() -> None:
    """When the API ignores the page number and sends no page count, paging should stop."""
    site = standard_site()
    first = site.endpoints["loud_sermon"][:1]
    site.overrides[f"{BASE}/wp-json/wp/v2/loud_sermon"] = lambda _request: httpx.Response(
        200, json=first
    )
    with pytest.raises(CatalogUnavailable):
        await build(site, page_size=1)


async def test_e8_malformed_api_payload_raises_catalog_unavailable() -> None:
    site = standard_site()
    del site.endpoints["loud_sermon"][0]["slug"]
    with pytest.raises(CatalogUnavailable):
        await build(site)


async def test_e9_unknown_series_id_excludes_the_sermon_and_marks_the_catalog_incomplete() -> None:
    site = standard_site()
    site.endpoints["loud_sermon"][0]["loud_sermon_series"] = [999]
    result, log = await build(site)
    assert "example-sermon-thirty-six" not in {s.slug for s in result.sermons}
    assert result.complete is False
    assert log.kinds("error") == ["unknown_term"]


async def test_e9_sermon_without_a_series_is_excluded() -> None:
    site = standard_site()
    site.endpoints["loud_sermon"][0]["loud_sermon_series"] = []
    result, log = await build(site)
    assert len(result.sermons) == 2
    assert result.complete is False
    assert log.kinds("error") == ["no_series"]


async def test_e10_multiple_speakers_uses_the_first_and_warns() -> None:
    site = standard_site()
    site.endpoints["loud_sermon"][0]["loud_sermon_speaker"] = [32, 31]
    result, log = await build(site)
    light = next(s for s in result.sermons if s.slug == "example-sermon-thirty-six")
    assert light.speaker is not None
    assert light.speaker.name == "Example Pastor F"
    assert log.kinds("warning") == ["multiple_terms"]
    assert result.complete is True


async def test_e11_sermon_missing_from_its_series_page_uses_its_own_date() -> None:
    site = standard_site()
    site.list_series("example-series-one", [("example-sermon-twenty", "September 21, 2025")])
    site.set_sermon_page("example-sermon-thirty-six", date="September 28, 2025")
    result, log = await build(site)
    light = next(s for s in result.sermons if s.slug == "example-sermon-thirty-six")
    assert light.date == dt.date(2025, 9, 28)
    assert log.kinds("warning") == ["date_fallback"]
    assert result.complete is True


async def test_e11_failed_series_page_falls_back_for_each_of_its_sermons() -> None:
    site = standard_site()
    site.fail(f"{BASE}/sermons/series/example-series-one/", 404)
    site.set_sermon_page("example-sermon-thirty-six", date="September 28, 2025")
    site.set_sermon_page("example-sermon-twenty", date="September 21, 2025")
    result, log = await build(site)
    assert len(result.sermons) == 3
    assert log.kinds("warning") == ["date_fallback", "date_fallback"]


async def test_e12_sermon_with_no_recoverable_date_is_excluded() -> None:
    site = standard_site()
    site.list_series("example-series-one", [("example-sermon-twenty", "September 21, 2025")])
    result, log = await build(site)  # no sermon page for example-sermon-thirty-six: 404
    assert "example-sermon-thirty-six" not in {s.slug for s in result.sermons}
    assert result.complete is False
    assert log.kinds("error") == ["date_unavailable"]


async def test_e32_an_unexpected_error_in_one_sermon_drops_only_that_sermon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = LoudWordPressSource._pending

    def flaky(self: LoudWordPressSource, api: ApiSermon, terms: Any, log: IssueLog) -> Any:
        if api.slug == "example-sermon-thirty-six":
            raise RuntimeError("boom")
        return original(self, api, terms, log)

    monkeypatch.setattr(LoudWordPressSource, "_pending", flaky)
    result, log = await build(standard_site())
    assert "example-sermon-thirty-six" not in {s.slug for s in result.sermons}
    assert result.sermons  # the other sermons survive
    assert result.complete is False
    assert log.kinds("error") == ["RuntimeError"]


async def test_e32_an_unexpected_error_while_dating_one_sermon_drops_only_that_sermon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = LoudWordPressSource._dated

    async def flaky(self: LoudWordPressSource, pending: Any, *rest: Any) -> Any:
        if pending.api.slug == "example-sermon-thirty-six":
            raise RuntimeError("boom")
        return await original(self, pending, *rest)

    monkeypatch.setattr(LoudWordPressSource, "_dated", flaky)
    result, log = await build(standard_site())
    assert "example-sermon-thirty-six" not in {s.slug for s in result.sermons}
    assert result.sermons
    assert result.complete is False
    assert log.kinds("error") == ["RuntimeError"]


async def test_e13_unknown_book_warns_but_keeps_the_passage() -> None:
    site = standard_site()
    site.endpoints["loud_sermon_passage"][0]["name"] = "Hezekiah 4:2"
    result, log = await build(site)
    light = next(s for s in result.sermons if s.slug == "example-sermon-thirty-six")
    assert light.passages[0].book is None
    assert light.passages[0].raw == "Hezekiah 4:2"
    assert result.complete is True
    assert log.kinds("warning") == ["passage_unparsed"]


async def test_e8_a_failed_term_fetch_cancels_the_sibling_term_fetches() -> None:
    site = standard_site()
    site.fail(f"{BASE}/wp-json/wp/v2/loud_sermon_speaker", 500)
    inner = site.handler

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(("loud_sermon_series", "loud_sermon_passage")):
            await asyncio.Event().wait()  # never answers; only cancellation ends it
        return await inner(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with client:
        source = LoudWordPressSource(CHURCH, client, FakeClock())
        with pytest.raises(CatalogUnavailable):
            await source.build_catalog(RecordingIssueLog())
    leftover = asyncio.all_tasks() - {asyncio.current_task()}
    assert leftover == set()


async def test_e11_an_unexpected_error_on_one_series_page_falls_back_for_that_series(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = standard_site()
    site.set_sermon_page("example-sermon-fifty", date="March 10, 2024")
    original = loud_html.parse_series_items

    def flaky(html_text: str, base_url: str = "") -> Any:
        if "example-sermon-fifty" in html_text:
            raise RuntimeError("parser exploded")
        return original(html_text, base_url)

    monkeypatch.setattr(loud_wordpress, "parse_series_items", flaky)
    result, log = await build(site)
    assert len(result.sermons) == 3
    assert result.complete is True
    assert log.kinds("warning") == ["date_fallback"]
    assert "RuntimeError" in log.issues[0].message


async def test_multiple_series_terms_use_the_first_and_warn() -> None:
    site = standard_site()
    site.endpoints["loud_sermon"][0]["loud_sermon_series"] = [501, 503]
    result, log = await build(site)
    light = next(s for s in result.sermons if s.slug == "example-sermon-thirty-six")
    assert light.series is not None
    assert light.series.id == "501"
    assert log.kinds("warning") == ["multiple_terms"]


async def test_e9_unknown_speaker_term_excludes_the_sermon() -> None:
    site = standard_site()
    site.endpoints["loud_sermon"][0]["loud_sermon_speaker"] = [999]
    result, log = await build(site)
    assert "example-sermon-thirty-six" not in {s.slug for s in result.sermons}
    assert result.complete is False
    assert log.kinds("error") == ["unknown_term"]
    assert "speaker 999" in log.issues[0].message


async def test_e9_unknown_passage_term_excludes_the_sermon() -> None:
    site = standard_site()
    site.endpoints["loud_sermon"][0]["loud_sermon_passage"] = [999]
    result, log = await build(site)
    assert "example-sermon-thirty-six" not in {s.slug for s in result.sermons}
    assert result.complete is False
    assert log.kinds("error") == ["unknown_term"]
    assert "passage 999" in log.issues[0].message


async def test_e12_sermon_page_without_a_date_element_is_date_unavailable() -> None:
    site = standard_site()
    site.list_series("example-series-one", [("example-sermon-twenty", "September 21, 2025")])
    site.set_sermon_page("example-sermon-thirty-six", audio="https://cdn.example/light.mp3")
    result, log = await build(site)
    assert "example-sermon-thirty-six" not in {s.slug for s in result.sermons}
    assert result.complete is False
    assert log.kinds("error") == ["date_unavailable"]


async def test_series_listing_reads_the_live_series_page() -> None:
    site = standard_site()
    async with site.client() as client:
        source = LoudWordPressSource(CHURCH, client, FakeClock())
        listing = await source.series_listing(SERIES_ONE)
    assert listing == frozenset(
        {f"{BASE}/sermons/example-sermon-thirty-six/", f"{BASE}/sermons/example-sermon-twenty/"}
    )


async def test_series_listing_reads_only_the_first_page() -> None:
    site = SiteFake()
    site.pages[SERIES_ONE.url] = (
        FIXTURES / "grace_fellowship" / "series_example_series_one.html"
    ).read_text(encoding="utf-8")
    async with site.client() as client:
        source = LoudWordPressSource(CHURCH, client, FakeClock())
        listing = await source.series_listing(SERIES_ONE)
    assert listing == frozenset(
        f"{BASE}/sermons/example-sermon-{number}/"
        for number in ("six", "five", "four", "three", "two", "one")
    )
    assert not [url for url in site.requests if "/page/" in url]


async def test_a_live_series_page_that_parses_to_nothing_lists_nothing() -> None:
    site = standard_site()
    site.pages[SERIES_ONE.url] = "<html><body><p>The theme changed.</p></body></html>"
    async with site.client() as client:
        source = LoudWordPressSource(CHURCH, client, FakeClock())
        assert await source.series_listing(SERIES_ONE) == frozenset()


async def test_a_failed_live_series_page_raises() -> None:
    site = standard_site()
    site.fail(SERIES_ONE.url, 404)
    async with site.client() as client:
        source = LoudWordPressSource(CHURCH, client, FakeClock())
        with pytest.raises(httpx.HTTPStatusError):
            await source.series_listing(SERIES_ONE)


async def test_parse_series_listing_reads_a_captured_series_page() -> None:
    html = (FIXTURES / "grace_fellowship" / "series_example_series_one.html").read_text(
        encoding="utf-8"
    )
    async with httpx.AsyncClient() as client:
        listing = LoudWordPressSource(CHURCH, client, FakeClock()).parse_series_listing(html)
    # The six sermons the page lists, without the ?type= variants, the speaker,
    # passage and series links, or the pagination links around them.
    assert listing == frozenset(
        f"{BASE}/sermons/example-sermon-{number}/"
        for number in ("six", "five", "four", "three", "two", "one")
    )


async def test_a_page_that_is_not_a_series_page_lists_nothing() -> None:
    html = (FIXTURES / "wayback" / "series_snapshot_unparseable.html").read_text(encoding="utf-8")
    async with httpx.AsyncClient() as client:
        source = LoudWordPressSource(CHURCH, client, FakeClock())
        assert source.parse_series_listing(html) == frozenset()


async def test_same_day_sermons_order_by_numeric_wordpress_id() -> None:
    """String ids keep M1's positions: id 999 still comes before id 1000 (ext spec 3.1)."""
    site = SiteFake()
    site.add_term("loud_sermon_series", 501, "Example Series One", "example-series-one", "series")
    for post_id, slug in ((1000, "second"), (999, "first")):
        site.add_sermon(
            post_id, slug, slug.title(), "2025-09-29T09:00:00", series=[501], speaker=[], passage=[]
        )
    site.list_series(
        "example-series-one", [("first", "September 28, 2025"), ("second", "September 28, 2025")]
    )
    result, log = await build(site)
    assert log.issues == []
    assert [(s.id, s.position) for s in result.sermons] == [("999", 1), ("1000", 2)]


async def test_entities_in_term_names_are_decoded() -> None:
    site = standard_site()
    site.endpoints["loud_sermon_series"][0]["name"] = "Faith &amp; Works"
    site.endpoints["loud_sermon_speaker"][0]["name"] = "Example O&#8217;Pastor"
    site.endpoints["loud_sermon_passage"][0]["name"] = "John 3:16&#8211;21"
    result, log = await build(site)
    light = next(s for s in result.sermons if s.slug == "example-sermon-thirty-six")
    assert light.series is not None
    assert light.series.name == "Faith & Works"
    assert light.speaker is not None
    assert light.speaker.name == "Example O\u2019Pastor"
    assert light.passages[0].raw == "John 3:16\u201321"
    assert log.issues == []


async def test_a_title_loses_its_tags_and_decodes_its_entities() -> None:
    site = standard_site()
    site.endpoints["loud_sermon"][0]["title"]["rendered"] = (
        "<em>Example</em> Sermon&#8217;s &#8211; Part One"
    )
    result, _ = await build(site)
    light = next(s for s in result.sermons if s.slug == "example-sermon-thirty-six")
    assert light.title == "Example Sermon\u2019s \u2013 Part One"


async def test_api_links_without_the_trailing_slash_still_match_the_series_page() -> None:
    site = standard_site()
    sermon = site.endpoints["loud_sermon"][0]
    sermon["link"] = f" {BASE}/sermons/example-sermon-thirty-six "  # no slash, padded
    site.endpoints["loud_sermon_series"][0]["link"] = f"{BASE}/sermons/series/example-series-one"
    site.pages[f"{BASE}/sermons/series/example-series-one/"] = series_page_html(
        [
            (f"{BASE}/sermons/example-sermon-thirty-six/?type=listen", "September 28, 2025"),
            (f"{BASE}/sermons/example-sermon-twenty/", "September 21, 2025"),
        ]
    )
    result, log = await build(site)
    assert log.issues == []
    light = next(s for s in result.sermons if s.slug == "example-sermon-thirty-six")
    assert light.date == dt.date(2025, 9, 28)
    assert light.page_url == f"{BASE}/sermons/example-sermon-thirty-six/"


@pytest.mark.parametrize(
    ("shown", "date"),
    [
        ("2025-09-28", dt.date(2025, 9, 28)),
        ("28 September 2025", dt.date(2025, 9, 28)),
        ("Sep 28, 2025", dt.date(2025, 9, 28)),
    ],
)
async def test_a_series_page_in_another_wordpress_date_format_gives_the_dates(
    shown: str, date: dt.date
) -> None:
    site = standard_site()
    site.list_series("example-series-one", [("example-sermon-thirty-six", shown)])
    site.set_sermon_page("example-sermon-twenty", date="September 21, 2025")
    result, log = await build(site)
    light = next(s for s in result.sermons if s.slug == "example-sermon-thirty-six")
    assert light.date == date
    assert log.kinds("warning") == ["date_fallback"]  # only the sermon this page leaves out


async def test_an_ambiguous_listed_date_is_not_guessed_and_the_reason_names_the_text() -> None:
    site = standard_site()
    site.list_series(
        "example-series-one",
        [("example-sermon-thirty-six", "03/04/2025"), ("example-sermon-twenty", "09/21/2025")],
    )
    site.set_sermon_page("example-sermon-thirty-six", date="September 28, 2025")
    site.set_sermon_page("example-sermon-twenty", date="September 21, 2025")
    result, log = await build(site)
    light = next(s for s in result.sermons if s.slug == "example-sermon-thirty-six")
    assert light.date == dt.date(2025, 9, 28)  # from its own page, not a guessed 03/04
    assert log.kinds("warning") == ["date_fallback", "date_fallback"]
    messages = {i.message for i in log.issues}
    assert any("lists the sermon, but its date '03/04/2025' did not parse" in m for m in messages)
    assert not any("is not listed" in m for m in messages)


async def test_e12_a_listed_sermon_with_an_unreadable_date_is_not_reported_as_unlisted() -> None:
    site = standard_site()
    site.list_series(
        "example-series-one",
        [
            ("example-sermon-thirty-six", "03/04/2025"),
            ("example-sermon-twenty", "September 21, 2025"),
        ],
    )
    result, log = await build(site)  # no sermon page: the fallback fails too
    assert "example-sermon-thirty-six" not in {s.slug for s in result.sermons}
    assert log.kinds("error") == ["date_unavailable"]
    assert "lists the sermon, but its date '03/04/2025' did not parse" in log.issues[0].message
    assert "is not listed" not in log.issues[0].message


async def test_relative_series_links_still_match_the_api_links() -> None:
    site = standard_site()
    site.pages[f"{BASE}/sermons/series/example-series-one/"] = series_page_html(
        [
            ("/sermons/example-sermon-thirty-six", "September 28, 2025"),
            ("//grace.example.org/sermons/example-sermon-twenty/", "September 21, 2025"),
        ]
    )
    result, log = await build(site)
    assert log.issues == []
    assert len(result.sermons) == 3


async def test_a_relative_audio_url_resolves_against_the_sermon_page() -> None:
    site = standard_site()
    site.pages[f"{BASE}/sermons/example-sermon-thirty-six/"] = (
        '<audio src="/wp-content/uploads/light.mp3?_=1"></audio>'
    )
    async with site.client() as client:
        source = LoudWordPressSource(CHURCH, client, FakeClock())
        url = await source.resolve_audio_url(make_sermon())
    assert url == f"{BASE}/wp-content/uploads/light.mp3"
