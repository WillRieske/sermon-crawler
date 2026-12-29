import datetime as dt
from pathlib import Path

import pytest

from sermon_crawler.sources.loud.pages import (
    SeriesItem,
    canonical_page_url,
    parse_audio_url,
    parse_series_items,
    parse_sermon_page_date,
    parse_site_date,
    strip_cache_buster,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "grace_fellowship"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_series_page_lists_sermons_with_their_preached_dates() -> None:
    items = parse_series_items(fixture("series_example_series_one.html"))
    base = "https://grace.example.org/sermons/example-sermon-"
    assert items == [
        SeriesItem(f"{base}six/", dt.date(2020, 2, 9)),
        SeriesItem(f"{base}five/", dt.date(2020, 2, 2)),
        SeriesItem(f"{base}four/", dt.date(2020, 1, 26)),
        SeriesItem(f"{base}three/", dt.date(2020, 1, 19)),
        SeriesItem(f"{base}two/", dt.date(2020, 1, 12)),
        SeriesItem(f"{base}one/", dt.date(2020, 1, 5)),
    ]


def test_buzzsprout_era_sermon_page() -> None:
    html = fixture("sermon_buzzsprout.html")
    assert parse_audio_url(html) == (
        "https://www.buzzsprout.com/1000001/episodes/10000001-example-sermon-six-example-pastor-a.mp3"
    )
    assert parse_sermon_page_date(html) == dt.date(2020, 2, 9)


def test_s3_era_sermon_page() -> None:
    html = fixture("sermon_s3.html")
    assert parse_audio_url(html) == (
        "https://example-bucket.s3.us-east-1.amazonaws.com/audio/"
        "Example+Series+Two/2015-03-01_ExampleSeriesTwo_ExamplePastorB.mp3"
    )
    assert parse_sermon_page_date(html) == dt.date(2015, 3, 1)


def item_html(date: str, href: str | None = "https://grace.example.org/sermons/x/") -> str:
    """A series-page item with a thumbnail link and a speaker span ahead of the real ones."""
    link = f'<h3><a href="{href}">X</a></h3>' if href is not None else "<h3>X</h3>"
    return (
        '<div class="loud_sermons_item_title">'
        '<a href="https://grace.example.org/thumbnail/"><img alt=""></a>'
        '<span class="loud_sermons_item_speaker">Example Pastor A</span>'
        f'<span class="loud_sermons_item_date">{date}</span>{link}</div>'
    )


def test_item_with_an_unparseable_date_has_no_date() -> None:
    assert parse_series_items(item_html("Someday")) == [
        SeriesItem("https://grace.example.org/sermons/x/", None, "Someday")
    ]


def test_item_reads_the_date_and_link_from_their_own_elements() -> None:
    assert parse_series_items(item_html("September 28, 2025")) == [
        SeriesItem("https://grace.example.org/sermons/x/", dt.date(2025, 9, 28))
    ]


def test_item_without_a_link_is_skipped() -> None:
    assert parse_series_items(item_html("September 28, 2025", href=None)) == []


@pytest.mark.parametrize("href", ["", " ", "#", " #top"], ids=["empty", "blank", "hash", "anchor"])
def test_item_with_a_blank_or_anchor_href_is_skipped(href: str) -> None:
    assert parse_series_items(item_html("September 28, 2025", href=href)) == []


def test_item_with_relative_links_resolves_them_against_the_series_page() -> None:
    items = parse_series_items(
        item_html("September 28, 2025", href="/sermons/example-sermon-one"),
        "https://grace.example.org/sermons/series/example-series-one/",
    )
    assert items == [
        SeriesItem("https://grace.example.org/sermons/example-sermon-one/", dt.date(2025, 9, 28))
    ]


def test_item_with_a_protocol_relative_link_takes_the_series_page_scheme() -> None:
    items = parse_series_items(
        item_html("September 28, 2025", href="//grace.example.org/sermons/x/"),
        "https://grace.example.org/sermons/series/example-series-one/",
    )
    assert [item.url for item in items] == ["https://grace.example.org/sermons/x/"]


def test_page_without_audio_has_no_audio_url() -> None:
    assert parse_audio_url("<html><body><p>Watch only</p></body></html>") is None


def test_audio_src_attribute_is_used_when_there_is_no_source_element() -> None:
    html = '<audio class="wp-audio-shortcode" src="https://cdn.example/a.mp3?_=2"></audio>'
    assert parse_audio_url(html) == "https://cdn.example/a.mp3"


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        (
            '<audio><source src="https://cdn.example/a.mp3?_=2"></audio>',
            "https://cdn.example/a.mp3",
        ),
        ("<audio><source></audio>", None),
        ('<audio><source src=""></audio>', None),
    ],
    ids=["source without type", "source without src", "source with empty src"],
)
def test_audio_source_element_edge_cases(html: str, expected: str | None) -> None:
    assert parse_audio_url(html) == expected


def audio_block(*sources: str) -> str:
    return "<audio>" + "".join(sources) + "</audio>"


def test_a_source_that_is_not_mpeg_does_not_beat_one_that_is() -> None:
    html = audio_block(
        '<source type="audio/mp4" src="https://cdn.example/a.m4a">',
        '<source type="audio/mpeg" src="https://cdn.example/a.mp3">',
    )
    assert parse_audio_url(html) == "https://cdn.example/a.mp3"


def test_a_source_outside_an_audio_element_is_not_audio() -> None:
    html = '<video><source src="https://cdn.example/clip.mp4"></video>'
    assert parse_audio_url(html) is None


def test_a_later_source_is_used_when_the_first_has_no_src() -> None:
    html = audio_block(
        '<source type="audio/mpeg" src="">', '<source src="https://cdn.example/b.mp3">'
    )
    assert parse_audio_url(html) == "https://cdn.example/b.mp3"


def test_the_sermon_player_wins_over_a_sidebar_player_before_it() -> None:
    html = (
        '<aside><audio><source type="audio/mpeg" src="https://cdn.example/latest.mp3"></audio>'
        '</aside><div class="loud_sermon_audio">'
        '<audio><source type="audio/mpeg" src="https://cdn.example/this.mp3"></audio></div>'
    )
    assert parse_audio_url(html) == "https://cdn.example/this.mp3"


def test_a_sermon_player_block_without_a_src_does_not_borrow_the_sidebar_player() -> None:
    html = (
        '<aside><audio src="https://cdn.example/latest.mp3"></audio></aside>'
        '<div class="loud_sermon_audio"><audio></audio></div>'
    )
    assert parse_audio_url(html) is None


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        ("/wp-content/uploads/a.mp3?_=1", "https://grace.example.org/wp-content/uploads/a.mp3"),
        ("//cdn.example.org/a.mp3?_=1", "https://cdn.example.org/a.mp3"),
        ("a.mp3", "https://grace.example.org/sermons/example-sermon-one/a.mp3"),
    ],
    ids=["relative path", "protocol-relative", "relative file"],
)
def test_audio_url_resolves_against_the_sermon_page(src: str, expected: str) -> None:
    html = f'<audio src="{src}"></audio>'
    page_url = "https://grace.example.org/sermons/example-sermon-one/"
    assert parse_audio_url(html, page_url) == expected


def test_page_without_a_date_raises() -> None:
    with pytest.raises(ValueError, match="loud_sermon_date"):
        parse_sermon_page_date("<html><body></body></html>")


@pytest.mark.parametrize(
    "text",
    [
        "September 28, 2025",
        "2025-09-28",
        "Sep 28, 2025",
        "28 September 2025",
        "28 Sep 2025",
    ],
)
def test_parse_site_date_reads_the_unambiguous_wordpress_formats(text: str) -> None:
    assert parse_site_date(text) == dt.date(2025, 9, 28)


@pytest.mark.parametrize("text", ["03/04/2025", "3/4/2025", "04.03.2025", "Someday", ""])
def test_parse_site_date_never_guesses_between_day_first_and_month_first(text: str) -> None:
    with pytest.raises(ValueError, match="unrecognized date"):
        parse_site_date(text)


def test_parse_site_date_tolerates_whitespace() -> None:
    assert parse_site_date("  September 8,\n 2025 ") == dt.date(2025, 9, 8)


def test_canonical_page_url() -> None:
    assert canonical_page_url("https://grace.example.org/sermons/x?type=listen#top") == (
        "https://grace.example.org/sermons/x/"
    )


def test_strip_cache_buster_keeps_other_parameters() -> None:
    assert strip_cache_buster("https://a.example/b.mp3?_=1&k=v") == "https://a.example/b.mp3?k=v"
    assert strip_cache_buster("https://a.example/b.mp3?_=1") == "https://a.example/b.mp3"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://a.example/b.mp3?dl&_=1", "https://a.example/b.mp3?dl"),
        ("https://a.example/b.mp3?x=a%20b&_=1", "https://a.example/b.mp3?x=a%20b"),
        ("https://a.example/b.mp3?_=1#t=30", "https://a.example/b.mp3#t=30"),
        ("https://a.example/b.mp3?k=&_=1", "https://a.example/b.mp3?k="),
        ("https://a.example/b.mp3?_&k=v", "https://a.example/b.mp3?k=v"),
        ("https://a.example/b.mp3?_k=1", "https://a.example/b.mp3?_k=1"),
        ("https://a.example/b.mp3?k=v&_=1&", "https://a.example/b.mp3?k=v&"),
    ],
    ids=[
        "blank value",
        "percent escape",
        "fragment",
        "empty value",
        "bare underscore",
        "prefix",
        "trailing ampersand",
    ],
)
def test_strip_cache_buster_leaves_the_rest_of_the_url_as_written(url: str, expected: str) -> None:
    assert strip_cache_buster(url) == expected


@pytest.mark.parametrize(
    "url", ["  https://grace.example.org/sermons/x  ", "https://grace.example.org/sermons/x/?a=1#b"]
)
def test_canonical_page_url_trims_whitespace_and_adds_the_slash(url: str) -> None:
    assert canonical_page_url(url) == "https://grace.example.org/sermons/x/"
