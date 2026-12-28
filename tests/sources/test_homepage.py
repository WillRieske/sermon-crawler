import httpx
import pytest

from sermon_crawler.sources.homepage import (
    fetch_homepage,
    normalize_url,
    propose_name,
    propose_slug,
)
from sermon_crawler.sources.protocol import Homepage
from tests.fakes import FakeClock


@pytest.mark.parametrize(
    ("text", "url"),
    [
        ("grace.example.org", "https://grace.example.org"),
        ("  http://grace.example.org/home ", "http://grace.example.org/home"),
        ("grace.example.org:8080", "https://grace.example.org:8080"),
    ],
)
def test_normalize_url_assumes_https(text: str, url: str) -> None:
    assert normalize_url(text) == url


@pytest.mark.parametrize(
    "text",
    [
        "",
        "https://",
        "ftp://grace.example.org",
        "grace example.org",
        "grace.example.org:http",
        "grace.example.org:99999",
        "https://[::1",
        "https://u:hunter2@grace.example.org",
        "https://grace.example.org:abc",
        "https://xn--a.org",
        "https://grace.example.org/\tx",
    ],
)
def test_normalize_url_rejects_what_is_not_a_web_address(text: str) -> None:
    with pytest.raises(ValueError, match="is not a web address"):
        normalize_url(text)


async def test_fetch_homepage_follows_redirects_to_the_final_address() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "grace.example.org":
            return httpx.Response(301, headers={"Location": "https://www.grace.example.org/hi/"})
        return httpx.Response(200, text="<title>Grace</title>")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, follow_redirects=True) as client:
        homepage = await fetch_homepage("https://grace.example.org", client, FakeClock())
    assert homepage == Homepage(
        url="https://www.grace.example.org/hi/", html="<title>Grace</title>"
    )


@pytest.mark.parametrize(
    ("url", "slug"),
    [
        ("https://www.gracechurch.example/", "gracechurch"),
        ("https://grace.example.org", "grace"),
        ("https://my_church.org/about", "my-church"),
    ],
)
def test_propose_slug_takes_the_first_label_of_the_host(url: str, slug: str) -> None:
    assert propose_slug(url) == slug


@pytest.mark.parametrize(
    ("html", "name"),
    [
        (
            '<meta property="og:site_name" content="Grace Fellowship"><title>Home | Grace</title>',
            "Grace Fellowship",
        ),
        ("<title> Grace: Downtown </title>", "Grace Downtown"),
        ('<meta property="og:site_name" content="  "><title>Grace</title>', "Grace"),
        ("<p>no title</p>", "grace.example.org"),
    ],
)
def test_propose_name_prefers_the_site_name_then_the_title_then_the_host(
    html: str, name: str
) -> None:
    assert propose_name(Homepage(url="https://www.grace.example.org/", html=html)) == name
