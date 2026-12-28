import tomllib
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel

from sermon_crawler.domain.church import Church
from sermon_crawler.sources.church_config import (
    ConfigInvalid,
    ConfigMissing,
    ConfiguredChurch,
    appended,
    load_church_config,
    parse_config,
    render_entry,
    toml_string,
)
from sermon_crawler.sources.loud.options import LoudOptions
from sermon_crawler.sources.loud.source import LoudWordPressSource
from sermon_crawler.sources.protocol import Detection
from sermon_crawler.sources.registry import ADAPTERS
from tests.fakes import FakeClock

ROOT = Path(__file__).resolve().parents[2]
GRACE = (
    "[churches.grace-fellowship]\n"
    'name = "Grace Fellowship"\n'
    'url = "https://grace.example.org/"\n'
    'adapter = "loud-wordpress"\n'
)


def parse(text: str) -> dict[str, ConfiguredChurch]:
    return parse_config(text, source="churches.toml")


def uncommented(text: str) -> str:
    """The example's ``# `` lines as TOML; its ``##`` lines are prose and stay comments."""
    return "\n".join(line.removeprefix("# ") for line in text.splitlines())


def test_a_valid_entry_loads_with_its_adapter_and_options() -> None:
    [(slug, configured)] = parse(GRACE).items()
    assert slug == "grace-fellowship"
    assert configured.church == Church(
        slug="grace-fellowship", name="Grace Fellowship", base_url="https://grace.example.org"
    )
    assert configured.adapter is ADAPTERS["loud-wordpress"]
    assert configured.options == LoudOptions()


def test_a_file_without_churches_configures_none() -> None:
    assert parse("# nothing yet\n") == {}


async def test_a_configured_church_makes_its_adapters_source() -> None:
    configured = parse(GRACE)["grace-fellowship"]
    async with httpx.AsyncClient() as client:
        source = configured.make_source(client, FakeClock())
    assert isinstance(source, LoudWordPressSource)
    assert source.church == configured.church


def test_a_file_saved_with_a_bom_loads(tmp_path: Path) -> None:
    path = tmp_path / "churches.toml"
    path.write_bytes(b"\xef\xbb\xbf" + GRACE.encode("utf-8"))
    assert list(load_church_config(path)) == ["grace-fellowship"]


def test_e36_a_missing_file_raises_config_missing_naming_both_remedies(tmp_path: Path) -> None:
    with pytest.raises(ConfigMissing, match=r"churches.example.toml") as caught:
        load_church_config(tmp_path / "churches.toml")
    assert "sermons add <url>" in str(caught.value)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[churches.grace\n", "churches.toml: not valid TOML"),
        ('title = "x"\n', "churches.toml: unknown top-level key 'title'"),
        ("churches = 3\n", "churches.toml: churches must be a table"),
        (
            GRACE.replace("grace-fellowship]", "Grace_Fellowship]"),
            "churches.toml: churches.Grace_Fellowship: the slug must be",
        ),
        (
            GRACE.replace('name = "Grace Fellowship"\n', ""),
            "churches.grace-fellowship.name: Field required",
        ),
        (
            GRACE + 'colour = "blue"\n',
            "churches.grace-fellowship.colour: Extra inputs are not permitted",
        ),
        (
            GRACE.replace('"loud-wordpress"', '"wix"'),
            "churches.grace-fellowship.adapter: unknown adapter 'wix'",
        ),
        (
            GRACE + '\n[churches.grace-fellowship.options]\nlisting_path = "/x"\n',
            "churches.grace-fellowship.options.listing_path: Extra inputs are not permitted",
        ),
        (
            GRACE.replace('"Grace Fellowship"', '"Grace: Fellowship"'),
            "churches.grace-fellowship.name: 'Grace: Fellowship' cannot be a folder name",
        ),
        (
            GRACE.replace('"Grace Fellowship"', '"   "'),
            "churches.grace-fellowship.name: '   ' has no characters a folder name can use",
        ),
        (
            GRACE.replace('"https://grace.example.org/"', '"grace.example.org"'),
            "churches.grace-fellowship.url: 'grace.example.org' is not an http or https address",
        ),
        (
            GRACE.replace('"https://grace.example.org/"', '"https://grace.example.org/?x=1"'),
            (
                "churches.grace-fellowship.url: 'https://grace.example.org/?x=1' "
                "has a query or fragment"
            ),
        ),
        *[
            (
                GRACE.replace('"https://grace.example.org/"', f'"{bad}"'),
                f"churches.grace-fellowship.url: {bad!r} {reason}",
            )
            for bad, reason in [
                ("https://grace.example.org:abc", "has a port that is not a number in range"),
                ("https://grace.example.org/\t", "has a space or control character"),
                (" https://grace.example.org", "has a space or control character"),
                ("https://grace.example.org/?", "has a query or fragment"),
                ("https://grace.example.org/#", "has a query or fragment"),
                ("https://u:p@grace.example.org", "has a user name or password"),
                ("https://xn--a.org", "is not an address a web request can use"),
                ("https://", "is not an http or https address"),
            ]
        ],
        (
            GRACE + GRACE.replace("grace-fellowship]", "grace-two]"),
            "churches.grace-two.name: 'Grace Fellowship' is also churches.grace-fellowship's name",
        ),
        (
            GRACE + GRACE.replace("grace-fellowship]", "grace-two]").replace("Grace F", "grace f"),
            "churches.grace-two.name: 'grace fellowship' is also churches.grace-fellowship's name",
        ),
        (
            "[churches]\ngrace = 3\n",
            "churches.grace: must be a table with name, url, and adapter",
        ),
    ],
)
def test_e37_an_invalid_config_names_the_file_church_and_field(text: str, message: str) -> None:
    with pytest.raises(ConfigInvalid) as caught:
        parse(text)
    assert message in str(caught.value)


def test_the_example_config_has_one_loadable_example_per_adapter() -> None:
    text = (ROOT / "churches.example.toml").read_text(encoding="utf-8")
    assert parse(text) == {}  # every example ships commented out
    churches = parse(uncommented(text))
    assert sorted(c.adapter.name for c in churches.values()) == sorted(ADAPTERS)
    for configured in churches.values():
        assert (urlsplit(configured.church.base_url).hostname or "").endswith("example.org")


def test_e37_a_config_path_that_cannot_be_read_raises_config_invalid(tmp_path: Path) -> None:
    with pytest.raises(ConfigInvalid, match="cannot be read"):
        load_church_config(tmp_path)  # a directory


def test_e37_a_file_that_is_not_utf8_raises_config_invalid(tmp_path: Path) -> None:
    path = tmp_path / "churches.toml"
    path.write_bytes(b"\xff\xfe[churches]\n")
    with pytest.raises(ConfigInvalid, match="not UTF-8 text"):
        load_church_config(path)


@given(st.text(alphabet=st.characters(exclude_categories=["Cs"])))
def test_toml_string_round_trips_any_text(text: str) -> None:
    assert tomllib.loads(f"v = {toml_string(text)}")["v"] == text


def test_toml_string_escapes_quotes_backslashes_and_control_characters() -> None:
    assert toml_string('a"b\\c\td\x7f') == '"a\\"b\\\\c\\u0009d\\u007F"'


def test_render_entry_writes_a_table_that_loads_back() -> None:
    detection = Detection("loud-wordpress", "https://grace.example.org", LoudOptions())
    entry = render_entry("grace-fellowship", "Grace Fellowship", detection)
    assert entry == GRACE.replace("https://grace.example.org/", "https://grace.example.org")
    assert list(parse(entry)) == ["grace-fellowship"]


def test_render_entry_writes_only_non_default_options_in_their_own_table() -> None:
    class Options(BaseModel):
        listing_path: str = "/sermons"
        strict: bool = False
        pages: int = 1

    options = Options(listing_path="/talks", strict=True)
    detection = Detection("x", "https://grace.example.org", options)
    assert render_entry("grace", "Grace", detection).endswith(
        '\n\n[churches.grace.options]\nlisting_path = "/talks"\nstrict = true\n'
    )


def test_render_entry_refuses_an_option_value_toml_cannot_take_from_it() -> None:
    class Options(BaseModel):
        ratio: float = 1.0

    detection = Detection("x", "https://grace.example.org", Options(ratio=0.5))
    with pytest.raises(TypeError, match=r"cannot write a float option value to churches\.toml"):
        render_entry("grace", "Grace", detection)


@pytest.mark.parametrize(
    ("original", "expected"),
    [
        (None, b"E\n"),
        (b"", b"E\n"),
        (b"a = 1\n", b"a = 1\n\nE\n"),
        (b"a = 1", b"a = 1\n\nE\n"),
        (b"a = 1\r\n", b"a = 1\r\n\r\nE\r\n"),
        (b"a = 1\r\nb = 2", b"a = 1\r\nb = 2\r\n\r\nE\r\n"),
        (b"\xef\xbb\xbfa = 1\n", b"\xef\xbb\xbfa = 1\n\nE\n"),
        (b"\xef\xbb\xbfa = 1\r\n", b"\xef\xbb\xbfa = 1\r\n\r\nE\r\n"),
    ],
)
def test_appended_adds_the_entry_after_a_blank_line_in_the_files_line_endings(
    original: bytes | None, expected: bytes
) -> None:
    assert appended(original, "E\n") == expected


def test_e37_a_deeply_nested_array_raises_config_invalid_not_recursion_error() -> None:
    with pytest.raises(ConfigInvalid, match="nested too deeply"):
        parse("a = " + "[" * 5000 + "]" * 5000)
