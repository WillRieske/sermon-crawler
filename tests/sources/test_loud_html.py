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
    link = f'<h3><a href="{href}">X</a></h3>' if href is not None else "<h3>X</h3>"
    return (
        '<div class="loud_sermons_item_title">'
        f'<span class="loud_sermons_item_date">{date}</span>{link}</div>'
    )


def test_item_with_an_unparseable_date_has_no_date() -> None:
    assert parse_series_items(item_html("Someday")) == [
        SeriesItem("https://grace.example.org/sermons/x/", None)
    ]


def test_item_without_a_link_is_skipped() -> None:
    assert parse_series_items(item_html("September 28, 2025", href=None)) == []


def test_item_with_an_empty_href_is_skipped() -> None:
    assert parse_series_items(item_html("September 28, 2025", href="")) == []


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


def test_page_without_a_date_raises() -> None:
    with pytest.raises(ValueError, match="loud_sermon_date"):
        parse_sermon_page_date("<html><body></body></html>")


def test_parse_site_date_tolerates_whitespace() -> None:
    assert parse_site_date("  September 8,\n 2025 ") == dt.date(2025, 9, 8)


def test_canonical_page_url() -> None:
    assert canonical_page_url("https://grace.example.org/sermons/x?type=listen#top") == (
        "https://grace.example.org/sermons/x/"
    )


def test_strip_cache_buster_keeps_other_parameters() -> None:
    assert strip_cache_buster("https://a.example/b.mp3?_=1&k=v") == "https://a.example/b.mp3?k=v"
    assert strip_cache_buster("https://a.example/b.mp3?_=1") == "https://a.example/b.mp3"
