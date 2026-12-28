"""Opt-in: proves the extractors still match a real site (`uv run pytest -m live`).

The site comes from the developer's own git-ignored files, so this file names no church:
`churches.toml` (or `SERMONS_CONFIG`) holds the church, and `local/live.toml` (or `SERMONS_LIVE`)
lists what to check. A relative `SERMONS_CONFIG` or `SERMONS_LIVE` is read from the folder the
test session started in:

    church = "<slug of a [churches.<slug>] table>"
    series_page = "<a series page URL>"
    s3_sermon_page = "<a sermon page whose mp3 is on S3>"

    [s3_sermon]          # one sermon, downloaded for real
    day = "YYYY-MM-DD"
    series = "<its series name>"
    id = "<its sermon id>"
    [s3_sermon.tags]     # the ID3 frames it must get, e.g. TIT2, TPE1, TALB, TDRC, TCON
    TCON = "Sermon"

    [buzzsprout_sermon]  # one recent sermon hosted on Buzzsprout
    day = "YYYY-MM-DD"
    series = "<its series name>"
    id = "<its sermon id>"

Without these files every test here skips.
"""

import json
import os
import sqlite3
import tomllib
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest
from mutagen.id3 import ID3

from sermon_crawler import cli
from sermon_crawler.app.context import ExitCode
from sermon_crawler.config import USER_AGENT
from sermon_crawler.sources.church_config import load_church_config, toml_string
from sermon_crawler.sources.loud.pages import parse_audio_url, parse_series_items
from sermon_crawler.storage.paths import LibraryPaths

pytestmark = [pytest.mark.live, pytest.mark.usefixtures("restore_logging", "no_ia_keys")]

ROOT = Path(__file__).resolve().parents[1]
START_DIR = Path.cwd()  # captured at import, before `no_ia_keys` changes directory
ACCEPTED = ("audio/", "application/octet-stream", "binary/octet-stream")


def _setting_path(variable: str, default: Path) -> Path:
    """The file an environment variable names, relative to `START_DIR`, else the default."""
    value = os.environ.get(variable)
    return START_DIR / value if value else default


@pytest.fixture
def no_ia_keys(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The live run never archives, so stray IA keys must not fail it (decision 10)."""
    monkeypatch.delenv("IA_ACCESS_KEY", raising=False)
    monkeypatch.delenv("IA_SECRET_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # away from any ./.env in the repo


@pytest.fixture
def live() -> dict[str, Any]:
    """What to check, from `local/live.toml` or `SERMONS_LIVE`."""
    path = _setting_path("SERMONS_LIVE", ROOT / "local" / "live.toml")
    if not path.is_file():
        pytest.skip("no local/live.toml (or SERMONS_LIVE), so there is no live site to check")
    values: dict[str, Any] = tomllib.loads(path.read_text(encoding="utf-8"))
    for section in ("s3_sermon", "buzzsprout_sermon"):
        sermon_id = values.get(section, {}).get("id")
        if sermon_id is not None and not isinstance(sermon_id, str):
            pytest.fail(f"[{section}] id in {path} must be a quoted string, not {sermon_id!r}")
    return values


def _church_config(tmp_path: Path, slug: str) -> Path:
    """A config holding only the live church, copied from the developer's churches.toml."""
    source = _setting_path("SERMONS_CONFIG", ROOT / "churches.toml")
    if not source.is_file():
        pytest.skip("no churches.toml (or SERMONS_CONFIG) to take the live church from")
    entry = tomllib.loads(source.read_text(encoding="utf-8-sig")).get("churches", {}).get(slug)
    if not isinstance(entry, dict):
        pytest.skip("churches.toml has no table for the church local/live.toml names")
    config = tmp_path / "churches.toml"
    config.write_text(
        f"[churches.{slug}]\n"  # the slug is bare: is_valid_slug already limits its characters
        + "".join(f"{key} = {toml_string(entry[key])}\n" for key in ("name", "url", "adapter")),
        encoding="utf-8",
    )
    return config


async def test_live_site_still_matches_the_extractors(live: dict[str, Any]) -> None:
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True
    ) as client:
        series = await client.get(live["series_page"])
        series.raise_for_status()
        items = parse_series_items(series.text)
        assert items
        assert all(item.date is not None for item in items)
        page = await client.get(items[0].url)
        page.raise_for_status()
        assert parse_audio_url(page.text) is not None  # the newest sermon's mp3 URL extracts
        # The S3 probe checks a second host; the Buzzsprout download has its own test.
        s3_page = await client.get(live["s3_sermon_page"])
        s3_page.raise_for_status()
        audio = parse_audio_url(s3_page.text)
        assert audio is not None
        async with client.stream("GET", audio, headers={"Range": "bytes=0-0"}) as probe:
            assert probe.status_code in (200, 206)
            assert probe.headers["content-type"].startswith(ACCEPTED)


def _run_one_sermon(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    live: dict[str, Any],
    sermon: dict[str, Any],
) -> tuple[int, str, Path, Path]:
    """Run the real CLI for one sermon: (exit code, stdout, library folder, config file)."""
    config = _church_config(tmp_path, live["church"])
    argv = [
        "--config", str(config),
        "fetch", "--church", live["church"],
        "--from", sermon["day"], "--to", sermon["day"], "--series", sermon["series"],
        "--out", str(tmp_path), "--no-archive",
    ]  # fmt: skip
    code = cli.main(argv)
    return code, capsys.readouterr().out, tmp_path, config


def _assert_run_succeeded(code: int, output: str, library: Path, sermon_id: str) -> None:
    """Exit OK; or ERRORS caused only by a catalog entry the real site publishes without a date.

    The live site has an unrelated sermon with no date (a catalog entry with kind
    ``date_unavailable``), which makes every full-catalog run exit with ERRORS. Nothing may go
    wrong for the target sermon.
    """
    if code == int(ExitCode.OK):
        return
    assert code == int(ExitCode.ERRORS), output
    logs = list(library.glob(".state/runs/*/errors.jsonl"))
    entries = [json.loads(line) for log in logs for line in log.read_text("utf-8").splitlines()]
    assert entries, output
    for entry in entries:
        assert entry["stage"] == "catalog", entry
        assert entry["kind"] == "date_unavailable", entry
        assert entry["sermon_id"] != sermon_id, entry


def _church_dir(config: Path, slug: str, library: Path) -> Path:
    """The folder the CLI saves into, from the church as the CLI loads it."""
    church = load_church_config(config)[slug].church
    church_dir = LibraryPaths(library, church).church_dir
    assert church_dir.is_dir(), f"no download folder at {church_dir}"
    return church_dir


def _ledger_rows(library: Path) -> list[tuple[str, str]]:
    """The (sermon id, file name) pair of every download the ledger records."""
    with closing(sqlite3.connect(library / ".state" / "state.db")) as db:
        return [
            (str(sermon_id), str(filename))
            for sermon_id, filename in db.execute("SELECT sermon_id, filename FROM downloads")
        ]


def _download_one(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    live: dict[str, Any],
    sermon: dict[str, Any],
) -> tuple[Path, Path]:
    """Download one sermon through the CLI; return its mp3 and the library folder."""
    code, output, library, config = _run_one_sermon(tmp_path, capsys, live, sermon)
    _assert_run_succeeded(code, output, library, sermon_id=sermon["id"])
    assert "downloaded 1" in output
    church_dir = _church_dir(config, live["church"], library)
    [mp3] = church_dir.glob("*.mp3")
    assert mp3.stat().st_size > 1_000_000
    return mp3, library


def test_live_downloads_one_s3_hosted_sermon(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], live: dict[str, Any]
) -> None:
    """When the sermon is hosted on S3, the CLI should download and tag it."""
    sermon = live["s3_sermon"]
    mp3, library = _download_one(tmp_path, capsys, live, sermon)
    assert not list(mp3.parent.glob("*.part"))
    tags = ID3(mp3)
    for frame, value in sermon["tags"].items():
        assert str(tags[frame]) == value, frame
    assert _ledger_rows(library) == [(sermon["id"], mp3.name)]


def test_live_downloads_one_buzzsprout_hosted_sermon(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], live: dict[str, Any]
) -> None:
    """When the sermon is hosted on Buzzsprout, the CLI should download it."""
    _download_one(tmp_path, capsys, live, live["buzzsprout_sermon"])
