from pathlib import Path

import pytest

from sermon_crawler.archive.credentials import (
    IaKeys,
    KeysIncomplete,
    KeysMalformed,
    KeysUnreadable,
    load_keys,
)

SECRET = "s3cr3t-value"


def write_env(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def test_no_keys_anywhere_means_anonymous(tmp_path: Path) -> None:
    assert load_keys({}, tmp_path / ".env") is None


def test_both_keys_from_the_environment(tmp_path: Path) -> None:
    environ = {"IA_ACCESS_KEY": "acc355", "IA_SECRET_KEY": SECRET}
    assert load_keys(environ, tmp_path / ".env") == IaKeys("acc355", SECRET)


def test_both_keys_from_the_dotenv_file(tmp_path: Path) -> None:
    path = write_env(tmp_path, f"IA_ACCESS_KEY=acc355\nIA_SECRET_KEY={SECRET}\n")
    assert load_keys({}, path) == IaKeys("acc355", SECRET)


def test_the_environment_wins_over_the_dotenv_file(tmp_path: Path) -> None:
    path = write_env(tmp_path, "IA_ACCESS_KEY=from-file\nIA_SECRET_KEY=file-secret\n")
    environ = {"IA_ACCESS_KEY": "from-env", "IA_SECRET_KEY": "env-secret"}
    assert load_keys(environ, path) == IaKeys("from-env", "env-secret")


@pytest.mark.parametrize(
    ("environ", "missing"),
    [
        ({"IA_ACCESS_KEY": "acc355"}, "IA_SECRET_KEY"),
        ({"IA_SECRET_KEY": SECRET}, "IA_ACCESS_KEY"),
        ({"IA_ACCESS_KEY": "acc355", "IA_SECRET_KEY": "  "}, "IA_SECRET_KEY"),
    ],
)
def test_exactly_one_key_is_incomplete(
    tmp_path: Path, environ: dict[str, str], missing: str
) -> None:
    with pytest.raises(KeysIncomplete, match=f"{missing} is not"):
        load_keys(environ, tmp_path / ".env")


def test_one_key_in_the_environment_and_the_other_in_the_file_is_complete(
    tmp_path: Path,
) -> None:
    path = write_env(tmp_path, f"IA_SECRET_KEY={SECRET}\n")
    assert load_keys({"IA_ACCESS_KEY": "acc355"}, path) == IaKeys("acc355", SECRET)


def test_the_secret_never_appears_in_a_repr() -> None:
    keys = IaKeys("acc355", SECRET)
    assert SECRET not in repr(keys)
    assert "acc355" in repr(keys)


def test_the_authorization_header_value() -> None:
    assert IaKeys("acc355", SECRET).authorization() == f"LOW acc355:{SECRET}"


def test_a_blank_environment_value_falls_through_to_the_dotenv_file(tmp_path: Path) -> None:
    path = write_env(tmp_path, f"IA_ACCESS_KEY=acc355\nIA_SECRET_KEY={SECRET}\n")
    environ = {"IA_ACCESS_KEY": "   ", "IA_SECRET_KEY": ""}
    assert load_keys(environ, path) == IaKeys("acc355", SECRET)


def test_a_blank_dotenv_value_counts_as_unset(tmp_path: Path) -> None:
    path = write_env(tmp_path, "IA_ACCESS_KEY=acc355\nIA_SECRET_KEY=   \n")
    with pytest.raises(KeysIncomplete, match="IA_SECRET_KEY is not"):
        load_keys({}, path)


def test_blank_values_everywhere_mean_anonymous(tmp_path: Path) -> None:
    path = write_env(tmp_path, "IA_ACCESS_KEY=\nIA_SECRET_KEY=\n")
    assert load_keys({"IA_ACCESS_KEY": " "}, path) is None


def test_a_dollar_brace_in_a_dotenv_secret_stays_literal(tmp_path: Path) -> None:
    path = write_env(tmp_path, "IA_ACCESS_KEY=acc355\nIA_SECRET_KEY=ab${IA_ACCESS_KEY}cd\n")
    assert load_keys({}, path) == IaKeys("acc355", "ab${IA_ACCESS_KEY}cd")


def test_an_undecodable_dotenv_file_is_a_clean_error_without_its_contents(
    tmp_path: Path,
) -> None:
    path = tmp_path / ".env"
    path.write_bytes(b"IA_SECRET_KEY=" + SECRET.encode() + b"\xff\xfe\n")
    with pytest.raises(KeysUnreadable, match="cannot read") as caught:
        load_keys({}, path)
    assert SECRET not in str(caught.value)
    assert "UnicodeDecodeError" in str(caught.value)


def test_an_unreadable_dotenv_file_is_a_clean_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_env(tmp_path, "IA_ACCESS_KEY=acc355\n")

    def refuse(*_args: object, **_kwargs: object) -> dict[str, str | None]:
        raise PermissionError(13, "denied")

    monkeypatch.setattr("sermon_crawler.archive.credentials.dotenv_values", refuse)
    with pytest.raises(KeysUnreadable, match="PermissionError"):
        load_keys({}, path)


@pytest.mark.parametrize(
    "value",
    [
        "top\nsecret",
        "top\r\nsecret",
        "top\tsecret",
        "top secret",
        "top\x00secret",
        "tøp",
        "top\x7f",
    ],
    ids=["newline", "crlf", "tab", "space", "nul", "non-ascii", "del"],
)
@pytest.mark.parametrize("name", ["IA_ACCESS_KEY", "IA_SECRET_KEY"])
def test_a_key_that_cannot_go_in_a_header_is_refused_without_quoting_it(
    tmp_path: Path, name: str, value: str
) -> None:
    """h11 would refuse the header and quote the whole value, which the run logs would keep."""
    environ = {"IA_ACCESS_KEY": "acc355", "IA_SECRET_KEY": SECRET, name: value}
    with pytest.raises(KeysMalformed, match=name) as caught:
        load_keys(environ, tmp_path / ".env")
    assert value.strip() not in str(caught.value)
    assert SECRET not in str(caught.value)


def test_a_quoted_dotenv_secret_spanning_two_lines_is_refused(tmp_path: Path) -> None:
    path = write_env(tmp_path, f'IA_ACCESS_KEY=acc355\nIA_SECRET_KEY="{SECRET}\nrest"\n')
    with pytest.raises(KeysMalformed, match="IA_SECRET_KEY") as caught:
        load_keys({}, path)
    assert SECRET not in str(caught.value)
    assert "rest" not in str(caught.value)


def test_surrounding_whitespace_is_still_stripped_not_refused(tmp_path: Path) -> None:
    environ = {"IA_ACCESS_KEY": " acc355\n", "IA_SECRET_KEY": f"\t{SECRET} "}
    assert load_keys(environ, tmp_path / ".env") == IaKeys("acc355", SECRET)
