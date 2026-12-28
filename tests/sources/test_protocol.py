import pytest

from sermon_crawler.sources.protocol import Homepage


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("https://grace.example.org/", "https://grace.example.org"),
        ("https://www.grace.example.org/welcome/?x=1#top", "https://www.grace.example.org"),
        ("http://grace.example.org:8080/home", "http://grace.example.org:8080"),
        ("http://u:secret@grace.example.org:8080/", "http://grace.example.org:8080"),
        ("https://[::1]:8443/x", "https://[::1]:8443"),
    ],
)
def test_the_origin_is_the_scheme_and_host_of_the_final_address(url: str, origin: str) -> None:
    assert Homepage(url=url, html="").origin == origin
