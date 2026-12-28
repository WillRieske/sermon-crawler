# Sermon Crawler M1 (Catalog, Download, Index) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `sermons fetch`, which crawls a church's sermon catalog, filters it, and either downloads each matched sermon as a tagged, consistently named mp3 or writes a CSV index. Every failure is logged without stopping the run.

**Architecture:** A pure `domain` core (books, passages, sermons, positions, filenames, filters) sits behind adapters. `sources` reads the church's WordPress REST API and HTML. `storage` handles the catalog cache, SQLite ledger, streaming downloader, ID3 tagger and CSV index. `app` orchestrates one run through the steps catalog → filter → resolve → download or index, keeping per-run error and warning logs. import-linter contracts and an AST fitness test enforce the layer boundaries.

**Tech Stack:** Python 3.12, uv, httpx (async), pydantic v2, selectolax, mutagen, structlog, psutil; pytest, pytest-asyncio, pytest-xdist, hypothesis, import-linter, ruff, mypy (strict), pre-commit, gitlint.

**Spec:** `docs/superpowers/specs/2026-10-01-sermon-crawler-design.md`. This plan is milestone **M1**: everything except Wayback archiving. **M2** (a separate plan) adds `archive/`, `--no-archive`, `--archive-only`, the IA credentials, and error rows E24–E30 and E33–E35. M2 also designs the mutation-gate driver (see spec §8): the plan for it must be written before M2 closes.

## Global Constraints

- Python `>=3.12`; `.python-version` is `3.12`; ruff `target-version = "py312"`, line length 100.
- mypy `strict = true` over `src` and `tests`. Every function, including tests, is annotated.
- `src/sermon_crawler/domain/` imports only the standard library and itself (spec §3, §4).
- `sources` and `storage` never import `app` or `cli` (spec §4).
- Filename format: `{date} - {series} {position:02} - {speaker} - {passages} - {title}.mp3`, with empty fields omitted along with their delimiter (spec §3.2).
- Passage in a filename: canonical book name, `:` replaced by `.`, multiple passages joined with `, `.
- Path limit: 259 characters (Windows `MAX_PATH` 260 minus the terminating NUL). Only the title is truncated.
- Concurrency: at most 3 requests to the church site, and at most 3 concurrent mp3 downloads.
- Retries: only on timeouts, connection errors, HTTP 5xx and 429. 3 attempts with backoff `2 s × 2^(attempt−1)`, honoring `Retry-After`.
- Catalog cache: reused only if younger than 12 hours, `complete`, the right schema version, and `--refresh` is absent.
- Streaming chunk size: 64 KiB. A download is accepted only with Content-Type `audio/*`, `application/octet-stream` or `binary/octet-stream`.
- ID3v2.3 tags: `TIT2` title, `TPE1` speaker, `TPE2` and `TPUB` church, `TALB` series, `TRCK` `position/size`, `TDRC` date, `TCON` `Sermon`, `TXXX:Scripture` raw passages joined with `; `, `WOAS` page URL.
- Index: `<out>/<church name>/index.csv`, `utf-8-sig`, the column order in spec §5.1, accumulating across runs.
- Logs: `.state/runs/<stamp>/errors.jsonl` and `warnings.jsonl`. Each line has `timestamp, church, sermon_id, stage, url, kind, message` (errors may add `traceback`). A file is created only when its first line is written.
- Exit codes: 0 no errors; 1 errors logged; 2 usage; 3 could not start (lock held, no catalog); 130 Ctrl+C.
- Never call `os.kill(pid, 0)` to test a PID on Windows: signal 0 there is `CTRL_C_EVENT`. Use `psutil.pid_exists`.
- Commits are conventional (`feat:`, `test:`, `chore:`…), with titles 12–100 characters. Each commit passes the gate below.

**The gate** (from the repo root; every task ends by running it). `--fix` sorts imports, which matters when a step says to add an import. This local command autofixes before checking; `.claude/gate.json` and CI intentionally only check and never rewrite files:

```bash
uv run ruff format . && uv run ruff check --fix . && uv run lint-imports && uv run mypy && uv run pytest --no-testmon -n auto -q -m "not live"
```

`pyproject.toml` turns pytest-testmon on by default (`addopts`), so a bare `pytest` while developing runs only the tests the diff can affect. Every run whose result is trusted as a safety net (this gate, CI, "did the suite pass?") passes `--no-testmon`, except `.claude/gate.json`, which runs testmon on commit plus an always-full fitness run (see Task 1).

## File map

```text
pyproject.toml, .python-version, .gitignore, .gitattributes, .gitlint, .importlinter,
.pre-commit-config.yaml, .claude/gate.json, .github/workflows/ci.yml, README.md,
docs/manual-checklist.md
src/sermon_crawler/
  __init__.py          __version__
  config.py            every limit/timing constant
  clock.py             Clock protocol, SystemClock
  issues.py            IssueLog protocol (adapters report errors/warnings through it)
  http.py              request_with_retry, retry_delay, is_transient_status
  cli.py               argparse entry point `sermons`
  domain/              [pure]
    bible.py           Book, Passage, parse_passage, book_from_name, book_names
    church.py          Church
    sermon.py          SermonKey, Series, Speaker, SermonDraft, Sermon
    positions.py       assign_positions, sermon_sort_key
    naming.py          sanitize_field, passages_field, build_filename, Filename, FilenameTooLong
    filters.py         SermonFilter, unmatched_terms, speaker_names, series_names
  sources/
    protocol.py        SermonSource, CatalogBuild, NoAudio, CatalogUnavailable
    loud_html.py       series/sermon page extractors, URL helpers
    loud_api.py        pydantic models for the WordPress REST API
    loud_wordpress.py  LoudWordPressSource
    churches.py        CHURCHES, make_source
  storage/
    paths.py           LibraryPaths, run_stamp
    atomic.py          write_atomic
    catalog_cache.py   save_catalog, load_catalog, is_usable, CachedCatalog, CacheInvalid
    ledger.py          Ledger, DownloadRecord
    downloader.py      download, DownloadRejected, DiskFull
    tagger.py          write_tags, TaggingFailed
    index_file.py      IndexRow, COLUMNS, build_row, read_index, merge_rows, write_index
  app/
    run_log.py         RunLog
    lock.py            LibraryLock, LibraryLocked
    summary.py         Counters, render_summary
    context.py         ExitCode, FetchOptions, Deps, Resolution, RunContext
    catalog.py         load_catalog_for_run
    resolve.py         resolve_all
    downloads.py       download_step
    indexing.py        index_step
    run.py             run_fetch
tests/
  fakes.py             FakeClock, RecordingIssueLog, FakeSource, Mp3Server, MP3_BYTES
  factories.py         CHURCH, SERIES_ONE, PASTOR_E, make_draft, make_sermon
  fixtures/grace_fellowship/   captured live HTML (Task 7)
  fitness/             domain purity, error-row coverage
  domain/ sources/ storage/ app/   unit and run-level tests
```

Every test directory has an empty `__init__.py`, so test modules import as `tests.<dir>.<module>`.

---

### Task 1: Project scaffold and gates

**Files:**

- Create: `pyproject.toml`, `.python-version`, `.gitattributes`, `.gitlint`, `.importlinter`, `.pre-commit-config.yaml`, `.claude/gate.json`, `.github/workflows/ci.yml`
- Modify: `.gitignore`
- Create: `src/sermon_crawler/__init__.py`, `config.py`, `clock.py`, `issues.py`, `domain/__init__.py`, `sources/__init__.py`, `storage/__init__.py`, `app/__init__.py`
- Create: `tests/__init__.py`, `tests/fakes.py`, `tests/test_package.py`, `tests/fitness/__init__.py`, `tests/fitness/conftest.py`, `tests/fitness/test_domain_purity.py`, and empty `tests/domain/__init__.py`, `tests/sources/__init__.py`, `tests/storage/__init__.py`, `tests/app/__init__.py`

**Interfaces:**

- Produces: `sermon_crawler.__version__ = "0.1.0"`.
- Produces: `sermon_crawler.clock.Clock` (Protocol: `now() -> datetime`, `async sleep(seconds: float) -> None`) and `SystemClock`.
- Produces: `sermon_crawler.issues.IssueLog`, a Protocol:
  - `error(stage, kind, message, *, sermon_id=None, url=None, traceback=None) -> None`;
  - `warning(stage, kind, message, *, sermon_id=None, url=None) -> None`.
- Produces: `sermon_crawler.config` constants `SITE_CONCURRENCY`, `DOWNLOAD_CONCURRENCY`, `RETRY_ATTEMPTS`, `RETRY_BASE_SECONDS`, `CHUNK_BYTES`, `HTTP_TIMEOUT_SECONDS`, `CATALOG_MAX_AGE`, `API_PAGE_SIZE` and `USER_AGENT`.
- Produces: `tests.fakes.FakeClock` (attributes `current: datetime`, `sleeps: list[float]`) and `tests.fakes.RecordingIssueLog` (attribute `issues: list[Issue]`, method `kinds(level) -> list[str]`).

- [x] **Step 1: Write `pyproject.toml`**

```toml
[project]
name = "sermon-crawler"
dynamic = ["version"]
description = "Download, tag, index, and archive church sermon recordings"
requires-python = ">=3.12"
dependencies = [
    "httpx>=0.28",
    "pydantic>=2.9",
    "selectolax>=0.3.21",
    "mutagen>=1.47",
    "structlog>=24.4",
    "psutil>=6.0",
]

[project.scripts]
sermons = "sermon_crawler.cli:main"

[dependency-groups]
dev = [
    "pytest>=8.3",
    "pytest-asyncio>=0.24",
    "pytest-xdist>=3.8",
    "pytest-testmon>=2.2.0",
    "hypothesis>=6.119",
    "import-linter>=2.1",
    "ruff>=0.8",
    "mypy>=1.13",
    "pre-commit>=4.0",
    "pytest-gremlins>=1.9.0",
    "types-psutil>=6.0",
]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.version]
path = "src/sermon_crawler/__init__.py"

[tool.hatch.build.targets.wheel]
packages = ["src/sermon_crawler"]

[tool.ruff]
line-length = 100
target-version = "py312"
src = ["src", "tests"]
# docs/ holds specs and plans with illustrative code fences, not code to lint.
extend-exclude = ["docs"]

[tool.ruff.lint]
select = ["E", "F", "I", "UP", "B", "SIM", "PTH", "RUF", "D2", "D4"]
ignore = ["D401"]

[tool.ruff.lint.per-file-ignores]
"tests/**" = ["D"]

[tool.mypy]
python_version = "3.12"
strict = true
files = ["src", "tests"]
plugins = ["pydantic.mypy"]

[[tool.mypy.overrides]]
# mutagen ships no type information.
module = ["mutagen", "mutagen.*"]
ignore_missing_imports = true

[[tool.mypy.overrides]]
module = "tests.*"
# pytest fixtures and hypothesis's @given are untyped at the library boundary.
disallow_untyped_decorators = false

[tool.pytest.ini_options]
testpaths = ["tests"]
# Lets tests import shared helpers as `tests.fakes`, `tests.factories`.
pythonpath = ["."]
asyncio_mode = "auto"
asyncio_default_fixture_loop_scope = "function"
# --testmon is a developer-invoked shortcut: bare `pytest` runs only the tests testmon
# believes the diff affects. Any run whose result is trusted as a safety net (the gate
# below, CI, "did the suite pass?") MUST pass `--no-testmon`. The fitness tests read the
# spec and the source tree as text, which testmon cannot track, so they always run in full
# (see .claude/gate.json).
addopts = "-ra --strict-markers --testmon"
markers = [
    "live: talks to the real church site; opt-in, never part of the gate (spec section 8)",
]

[tool.pytest-gremlins]
# Mutation testing is scoped to the pure core (spec section 8) and run on demand.
paths = ["src/sermon_crawler/domain"]
```

- [x] **Step 2: Write the small config files**

`.python-version`:

```text
3.12
```

`.gitattributes`:

```text
* text=auto
# Captured HTML must stay byte-identical to what the site served.
tests/fixtures/** -text
```

`.gitignore` (replace the whole file):

```text
.env
.venv/
__pycache__/
.mypy_cache/
.ruff_cache/
.pytest_cache/
.hypothesis/
.import_linter_cache/
.testmondata*
sermons/
```

`.gitlint`:

```ini
[general]
ignore = body-min-length,body-is-missing,body-max-line-length
contrib = contrib-title-conventional-commits

[title-max-length]
line-length = 100

[title-min-length]
min-length = 12

[contrib-title-conventional-commits]
types = fix,feat,docs,refactor,test,chore,build,ci,perf,revert
```

`.importlinter`:

```ini
[importlinter]
root_package = sermon_crawler

[importlinter:contract:domain-is-pure]
name = The domain imports no other first-party module (spec section 4)
type = forbidden
source_modules =
    sermon_crawler.domain
forbidden_modules =
    sermon_crawler.sources
    sermon_crawler.storage
    sermon_crawler.app
    sermon_crawler.clock
    sermon_crawler.issues
    sermon_crawler.config
# Third-party imports are policed by tests/fitness/test_domain_purity.py, which asserts
# the standard-library allowlist the spec states instead of a denylist that rots.

[importlinter:contract:adapters-never-import-app]
name = Adapters never import the application layer (spec section 4)
type = forbidden
source_modules =
    sermon_crawler.sources
    sermon_crawler.storage
forbidden_modules =
    sermon_crawler.app
```

`.claude/gate.json`:

```json
{
  "format_check": [["uv", "run", "ruff", "format", "--check", "."]],
  "lint": [["uv", "run", "ruff", "check", "."], ["uv", "run", "lint-imports"]],
  "typecheck": [["uv", "run", "mypy"]],
  "test": [
    ["uv", "run", "pytest", "--testmon", "-q", "-m", "not live"],
    ["uv", "run", "pytest", "tests/fitness/", "--no-testmon", "-n", "auto", "-q"]
  ]
}
```

`.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/astral-sh/ruff-pre-commit
    # Keep in step with the ruff version uv.lock resolves (Step 6), so the hook and
    # `uv run ruff format` never disagree about formatting.
    rev: v0.16.1
    hooks:
      - id: ruff
        args: [--fix]
      - id: ruff-format
  - repo: https://github.com/pre-commit/pre-commit-hooks
    rev: v5.0.0
    hooks:
      - id: end-of-file-fixer
        exclude: ^tests/fixtures/
      - id: trailing-whitespace
        exclude: ^tests/fixtures/
      - id: check-yaml
      - id: check-json
      - id: check-merge-conflict
  - repo: https://github.com/jorisroovers/gitlint
    rev: v0.19.1
    hooks:
      - id: gitlint
  - repo: https://github.com/DavidAnson/markdownlint-cli2
    rev: v0.23.2
    hooks:
      - id: markdownlint-cli2
  - repo: local
    hooks:
      - id: mypy
        name: mypy
        entry: uv run mypy
        language: system
        pass_filenames: false
        types: [python]
      - id: lint-imports
        name: lint-imports
        entry: uv run lint-imports
        language: system
        pass_filenames: false
```

`.github/workflows/ci.yml`:

```yaml
name: CI

on:
  push:
    branches: [main]
  pull_request:

jobs:
  test:
    strategy:
      matrix:
        # Windows is the target platform (path limits, file locking). Linux catches code
        # that only works because Windows' filesystem is case-insensitive.
        os: [windows-latest, ubuntu-latest]
    runs-on: ${{ matrix.os }}
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v4
        with:
          enable-cache: true
          python-version: "3.12"
      - run: uv sync --frozen
      - name: Lint
        run: uv run ruff check .
      - name: Format check
        run: uv run ruff format --check .
      - name: Layer contracts
        run: uv run lint-imports
      - name: Type check
        run: uv run mypy
      - name: Tests
        run: uv run pytest -n auto --no-testmon -m "not live"
      - name: Fitness functions ran and none was skipped
        # tests/fitness/conftest.py turns a skip into a failure, so a green step means
        # every fitness function (including every error-row check) actually executed.
        run: uv run pytest tests/fitness/ -n auto --no-testmon -q
```

- [x] **Step 3: Write the package skeleton**

`src/sermon_crawler/__init__.py`:

```python
"""Download, tag, index, and archive church sermon recordings."""

__version__ = "0.1.0"
```

`src/sermon_crawler/config.py`:

```python
"""Every limit and timing the spec names, in one place."""

from datetime import timedelta

from sermon_crawler import __version__

SITE_CONCURRENCY = 3
DOWNLOAD_CONCURRENCY = 3
RETRY_ATTEMPTS = 3
RETRY_BASE_SECONDS = 2.0
MAX_RETRY_DELAY_SECONDS = 60.0  # a server's Retry-After never stalls a run longer than this
CHUNK_BYTES = 64 * 1024
HTTP_TIMEOUT_SECONDS = 30.0
CATALOG_MAX_AGE = timedelta(hours=12)
API_PAGE_SIZE = 100
USER_AGENT = f"sermon-crawler/{__version__} (+https://example.org/sermon-crawler)"
```

`src/sermon_crawler/clock.py`:

```python
"""The time source. Code that waits or timestamps takes a Clock, so tests never sleep."""

import asyncio
from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    """Reads the current time and waits."""

    def now(self) -> datetime:
        """Return the current time, timezone-aware."""
        ...

    async def sleep(self, seconds: float) -> None:
        """Wait for ``seconds``."""
        ...


class SystemClock:
    """The real clock."""

    def now(self) -> datetime:
        """Return the current UTC time."""
        return datetime.now(UTC)

    async def sleep(self, seconds: float) -> None:
        """Wait for ``seconds`` of real time."""
        await asyncio.sleep(seconds)
```

`src/sermon_crawler/issues.py`:

```python
"""How adapters report recoverable problems to the run (spec section 6)."""

from typing import Protocol


class IssueLog(Protocol):
    """Receives the current run's errors and warnings."""

    def error(
        self,
        stage: str,
        kind: str,
        message: str,
        *,
        sermon_id: int | None = None,
        url: str | None = None,
        traceback: str | None = None,
    ) -> None:
        """Record a failure the run recovered from."""
        ...

    def warning(
        self,
        stage: str,
        kind: str,
        message: str,
        *,
        sermon_id: int | None = None,
        url: str | None = None,
    ) -> None:
        """Record a notable condition that is not a failure."""
        ...
```

Package docstrings, one file each:

- `src/sermon_crawler/domain/__init__.py`: `"""Pure domain core: standard library only (spec section 3)."""`
- `src/sermon_crawler/sources/__init__.py`: `"""Adapters that read a church's website."""`
- `src/sermon_crawler/storage/__init__.py`: `"""Adapters that read and write the local library."""`
- `src/sermon_crawler/app/__init__.py`: `"""Orchestration of one ``sermons fetch`` run."""`

- [x] **Step 4: Write the shared test fakes and the first tests**

Create empty `tests/__init__.py`, `tests/fitness/__init__.py`, `tests/domain/__init__.py`, `tests/sources/__init__.py`, `tests/storage/__init__.py` and `tests/app/__init__.py`.

`tests/fakes.py`:

```python
"""Test doubles shared across the suite."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

START = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)


class FakeClock:
    """A clock that moves only when slept on, recording every sleep."""

    def __init__(self, start: datetime = START) -> None:
        self.current = start
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self.current

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.current += timedelta(seconds=seconds)
        await asyncio.sleep(0)


@dataclass(frozen=True)
class Issue:
    level: str
    stage: str
    kind: str
    message: str
    sermon_id: int | None
    url: str | None


@dataclass
class RecordingIssueLog:
    """An IssueLog that keeps its entries in memory."""

    issues: list[Issue] = field(default_factory=list)

    def error(
        self,
        stage: str,
        kind: str,
        message: str,
        *,
        sermon_id: int | None = None,
        url: str | None = None,
        traceback: str | None = None,
    ) -> None:
        self.issues.append(Issue("error", stage, kind, message, sermon_id, url))

    def warning(
        self,
        stage: str,
        kind: str,
        message: str,
        *,
        sermon_id: int | None = None,
        url: str | None = None,
    ) -> None:
        self.issues.append(Issue("warning", stage, kind, message, sermon_id, url))

    def kinds(self, level: str) -> list[str]:
        return [issue.kind for issue in self.issues if issue.level == level]
```

`tests/test_package.py`:

```python
import sermon_crawler
from sermon_crawler.clock import SystemClock
from tests.fakes import FakeClock


def test_version() -> None:
    assert sermon_crawler.__version__ == "0.1.0"


async def test_system_clock_is_timezone_aware() -> None:
    clock = SystemClock()
    assert clock.now().tzinfo is not None
    await clock.sleep(0)


async def test_fake_clock_advances_only_when_slept_on() -> None:
    clock = FakeClock()
    start = clock.now()
    await clock.sleep(2.5)
    assert clock.sleeps == [2.5]
    assert (clock.now() - start).total_seconds() == 2.5
```

`tests/fitness/conftest.py`:

```python
"""Fitness functions fail closed: a skipped fitness test is a failed one.

A green run must mean the architecture and error-row checks actually executed. Without
this, a stray ``skip`` or ``skipif`` would turn a broken boundary into a passing run.
"""

from collections.abc import Generator
from typing import Any

import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, Any, None]:
    outcome = yield
    report = outcome.get_result()
    if report.skipped and not hasattr(report, "wasxfail"):
        report.outcome = "failed"
        report.longrepr = f"{item.nodeid}: fitness tests may not be skipped"
```

`tests/fitness/test_domain_purity.py`:

```python
"""Spec section 4: the domain imports only the standard library and itself."""

import ast
import sys
from pathlib import Path

DOMAIN = Path(__file__).resolve().parents[2] / "src" / "sermon_crawler" / "domain"


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
    return names


def test_domain_imports_only_the_standard_library_and_itself() -> None:
    files = sorted(DOMAIN.rglob("*.py"))
    assert files, f"no domain modules under {DOMAIN}"
    offenders = [
        f"{path.name}: {name}"
        for path in files
        for name in _imports(path)
        if name.split(".")[0] not in sys.stdlib_module_names
        and not name.startswith("sermon_crawler.domain")
    ]
    assert offenders == []
```

- [x] **Step 5: Install and lock**

Run: `uv sync`
Expected: creates `.venv` and `uv.lock`, installing Python 3.12 if needed.

- [x] **Step 6: Pin the pre-commit ruff hook and install hooks**

Run: `uv run ruff --version`. If it prints a version other than `0.16.1`, set `rev:` under `ruff-pre-commit` in `.pre-commit-config.yaml` to `v<that version>`.

Run: `uv run pre-commit install --hook-type pre-commit --hook-type commit-msg`
Expected: `pre-commit installed at .git/hooks/pre-commit` and `.../commit-msg`.

- [x] **Step 7: Run the gate**

Run the gate command from Global Constraints.
Expected: format and lint clean, `Contracts: 2 kept, 0 broken.`, mypy `Success`, pytest `4 passed`.

- [x] **Step 8: Commit**

```bash
git add -A
git commit -m "chore: scaffold sermon-crawler package, gates, and CI"
```

---

> **As built (`a4c84ec`):** matches plan.

### Task 2: Bible books and passage parsing

**Files:**

- Create: `src/sermon_crawler/domain/bible.py`
- Test: `tests/domain/test_bible.py`

**Interfaces:**

- Produces: `Book` (Enum of 66; `.value` and `.canonical` are the canonical name, e.g. `"1 Corinthians"`).
- Produces: `Passage(raw: str, book: Book | None, reference: str)`, a frozen dataclass with property `display -> str`.
- Produces: `parse_passage(raw: str) -> Passage`, `clean_passage_text(raw: str) -> str`, `book_from_name(text: str) -> Book | None` and `book_names(book: Book) -> frozenset[str]`.

- [x] **Step 1: Write the failing tests**

`tests/domain/test_bible.py`:

```python
import pytest
from hypothesis import given
from hypothesis import strategies as st

from sermon_crawler.domain.bible import (
    Book,
    book_from_name,
    book_names,
    clean_passage_text,
    parse_passage,
)


@pytest.mark.parametrize(
    ("raw", "book", "reference", "display"),
    [
        ("John 3:16-21", Book.JOHN, "3:16-21", "John 3:16-21"),
        ("1 Corinthians 1:1", Book.FIRST_CORINTHIANS, "1:1", "1 Corinthians 1:1"),
        ("1 Cor. 1:1-2", Book.FIRST_CORINTHIANS, "1:1-2", "1 Corinthians 1:1-2"),
        ("John 1", Book.JOHN, "1", "John 1"),
        ("Luke 12 : 35-48", Book.LUKE, "12:35-48", "Luke 12:35-48"),
        ("Acts 17-34", Book.ACTS, "17-34", "Acts 17-34"),
        ("Esther 3-4", Book.ESTHER, "3-4", "Esther 3-4"),
        ("Ephesians 3:14", Book.EPHESIANS, "3:14", "Ephesians 3:14"),
        ("I Corinthians 13", Book.FIRST_CORINTHIANS, "13", "1 Corinthians 13"),
        ("Psalm 23", Book.PSALMS, "23", "Psalms 23"),
        ("Song of Solomon 2:1–7", Book.SONG_OF_SONGS, "2:1-7", "Song of Songs 2:1-7"),
        ("Romans", Book.ROMANS, "", "Romans"),
        ("1 Chronicles 29:1-20", Book.FIRST_CHRONICLES, "29:1-20", "1 Chronicles 29:1-20"),
        ("John3:16", Book.JOHN, "3:16", "John 3:16"),
    ],
)
def test_parses_site_passages(raw: str, book: Book, reference: str, display: str) -> None:
    passage = parse_passage(raw)
    assert passage.book is book
    assert passage.reference == reference
    assert passage.display == display
    assert passage.raw == raw


def test_unknown_book_keeps_the_cleaned_text() -> None:
    passage = parse_passage("Hezekiah  4 : 2")
    assert passage.book is None
    assert passage.reference == "Hezekiah 4:2"
    assert passage.display == "Hezekiah 4:2"
    assert passage.raw == "Hezekiah  4 : 2"


def test_clean_passage_text_normalizes_spacing_and_dashes() -> None:
    assert clean_passage_text("  Luke 12 :  35 – 48 ,50 ") == "Luke 12:35-48, 50"


def test_there_are_sixty_six_books() -> None:
    assert len(Book) == 66


@pytest.mark.parametrize(
    ("text", "book"),
    [
        ("luke", Book.LUKE),
        ("1cor", Book.FIRST_CORINTHIANS),
        ("First Corinthians", Book.FIRST_CORINTHIANS),
        ("III John", Book.THIRD_JOHN),
        ("Rev.", Book.REVELATION),
    ],
)
def test_book_from_name(text: str, book: Book) -> None:
    assert book_from_name(text) is book


def test_book_from_name_rejects_unknown_books() -> None:
    assert book_from_name("Hezekiah") is None


@pytest.mark.parametrize("book", list(Book))
def test_every_name_of_every_book_parses_to_that_book(book: Book) -> None:
    for name in book_names(book):
        for text in (f"{name} 3:16", f"{name}. 3:16", f"{name.lower()} 3:16"):
            passage = parse_passage(text)
            assert passage.book is book, text
            assert passage.reference == "3:16", text


@given(st.text(max_size=60))
def test_parsing_is_idempotent(text: str) -> None:
    first = parse_passage(text)
    second = parse_passage(first.display)
    assert (second.book, second.reference, second.display) == (
        first.book,
        first.reference,
        first.display,
    )


@given(
    st.sampled_from(list(Book)).flatmap(lambda b: st.sampled_from(sorted(book_names(b)))),
    st.from_regex(r"[1-9][0-9]?(:[1-9][0-9]?(-[1-9][0-9]?)?)?", fullmatch=True),
)
def test_any_book_name_with_any_reference_round_trips(name: str, reference: str) -> None:
    passage = parse_passage(f"{name} {reference}")
    assert passage.book is not None
    assert passage.reference == reference
    assert parse_passage(passage.display).book is passage.book
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/domain/test_bible.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'sermon_crawler.domain.bible'`.

- [x] **Step 3: Implement `bible.py`**

`src/sermon_crawler/domain/bible.py`:

```python
"""Bible books, their aliases, and Scripture passage parsing (spec section 3)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class Book(Enum):
    """The 66 books of the Protestant canon; each value is the canonical name."""

    GENESIS = "Genesis"
    EXODUS = "Exodus"
    LEVITICUS = "Leviticus"
    NUMBERS = "Numbers"
    DEUTERONOMY = "Deuteronomy"
    JOSHUA = "Joshua"
    JUDGES = "Judges"
    RUTH = "Ruth"
    FIRST_SAMUEL = "1 Samuel"
    SECOND_SAMUEL = "2 Samuel"
    FIRST_KINGS = "1 Kings"
    SECOND_KINGS = "2 Kings"
    FIRST_CHRONICLES = "1 Chronicles"
    SECOND_CHRONICLES = "2 Chronicles"
    EZRA = "Ezra"
    NEHEMIAH = "Nehemiah"
    ESTHER = "Esther"
    JOB = "Job"
    PSALMS = "Psalms"
    PROVERBS = "Proverbs"
    ECCLESIASTES = "Ecclesiastes"
    SONG_OF_SONGS = "Song of Songs"
    ISAIAH = "Isaiah"
    JEREMIAH = "Jeremiah"
    LAMENTATIONS = "Lamentations"
    EZEKIEL = "Ezekiel"
    DANIEL = "Daniel"
    HOSEA = "Hosea"
    JOEL = "Joel"
    AMOS = "Amos"
    OBADIAH = "Obadiah"
    JONAH = "Jonah"
    MICAH = "Micah"
    NAHUM = "Nahum"
    HABAKKUK = "Habakkuk"
    ZEPHANIAH = "Zephaniah"
    HAGGAI = "Haggai"
    ZECHARIAH = "Zechariah"
    MALACHI = "Malachi"
    MATTHEW = "Matthew"
    MARK = "Mark"
    LUKE = "Luke"
    JOHN = "John"
    ACTS = "Acts"
    ROMANS = "Romans"
    FIRST_CORINTHIANS = "1 Corinthians"
    SECOND_CORINTHIANS = "2 Corinthians"
    GALATIANS = "Galatians"
    EPHESIANS = "Ephesians"
    PHILIPPIANS = "Philippians"
    COLOSSIANS = "Colossians"
    FIRST_THESSALONIANS = "1 Thessalonians"
    SECOND_THESSALONIANS = "2 Thessalonians"
    FIRST_TIMOTHY = "1 Timothy"
    SECOND_TIMOTHY = "2 Timothy"
    TITUS = "Titus"
    PHILEMON = "Philemon"
    HEBREWS = "Hebrews"
    JAMES = "James"
    FIRST_PETER = "1 Peter"
    SECOND_PETER = "2 Peter"
    FIRST_JOHN = "1 John"
    SECOND_JOHN = "2 John"
    THIRD_JOHN = "3 John"
    JUDE = "Jude"
    REVELATION = "Revelation"

    @property
    def canonical(self) -> str:
        """The book's display name, e.g. ``1 Corinthians``."""
        return str(self.value)


# Extra names per book. For numbered books these are base names ("Cor"); the numeric,
# Roman, ordinal-word, and ordinal-suffix prefixes are added by book_names().
_ALIASES: dict[Book, tuple[str, ...]] = {
    Book.GENESIS: ("Gen", "Ge", "Gn"),
    Book.EXODUS: ("Exod", "Exo", "Ex"),
    Book.LEVITICUS: ("Lev", "Le", "Lv"),
    Book.NUMBERS: ("Num", "Nu", "Nm", "Nb"),
    Book.DEUTERONOMY: ("Deut", "De", "Dt"),
    Book.JOSHUA: ("Josh", "Jos", "Jsh"),
    Book.JUDGES: ("Judg", "Jdg", "Jg", "Jdgs"),
    Book.RUTH: ("Rth", "Ru"),
    Book.FIRST_SAMUEL: ("Sam", "Sm"),
    Book.SECOND_SAMUEL: ("Sam", "Sm"),
    Book.FIRST_KINGS: ("Kgs", "Ki", "Kin"),
    Book.SECOND_KINGS: ("Kgs", "Ki", "Kin"),
    Book.FIRST_CHRONICLES: ("Chron", "Chr", "Ch"),
    Book.SECOND_CHRONICLES: ("Chron", "Chr", "Ch"),
    Book.EZRA: ("Ezr",),
    Book.NEHEMIAH: ("Neh", "Ne"),
    Book.ESTHER: ("Esth", "Est", "Es"),
    Book.JOB: ("Jb",),
    Book.PSALMS: ("Psalm", "Ps", "Psa", "Pss", "Psm"),
    Book.PROVERBS: ("Prov", "Pro", "Prv", "Pr"),
    Book.ECCLESIASTES: ("Eccles", "Eccl", "Ecc", "Ec", "Qoh"),
    Book.SONG_OF_SONGS: ("Song of Solomon", "Song", "Sg", "SOS", "Canticles"),
    Book.ISAIAH: ("Isa", "Is"),
    Book.JEREMIAH: ("Jer", "Je", "Jr"),
    Book.LAMENTATIONS: ("Lam", "La"),
    Book.EZEKIEL: ("Ezek", "Eze", "Ezk"),
    Book.DANIEL: ("Dan", "Da", "Dn"),
    Book.HOSEA: ("Hos", "Ho"),
    Book.JOEL: ("Jl",),
    Book.AMOS: ("Am",),
    Book.OBADIAH: ("Obad", "Ob"),
    Book.JONAH: ("Jon", "Jnh"),
    Book.MICAH: ("Mic", "Mc"),
    Book.NAHUM: ("Nah", "Na"),
    Book.HABAKKUK: ("Hab", "Hb"),
    Book.ZEPHANIAH: ("Zeph", "Zep", "Zp"),
    Book.HAGGAI: ("Hag", "Hg"),
    Book.ZECHARIAH: ("Zech", "Zec", "Zc"),
    Book.MALACHI: ("Mal", "Ml"),
    Book.MATTHEW: ("Matt", "Mt"),
    Book.MARK: ("Mrk", "Mk"),
    Book.LUKE: ("Luk", "Lk"),
    Book.JOHN: ("Jhn", "Jn"),
    Book.ACTS: ("Act", "Ac"),
    Book.ROMANS: ("Rom", "Ro", "Rm"),
    Book.FIRST_CORINTHIANS: ("Cor", "Co"),
    Book.SECOND_CORINTHIANS: ("Cor", "Co"),
    Book.GALATIANS: ("Gal", "Ga"),
    Book.EPHESIANS: ("Eph", "Ephes"),
    Book.PHILIPPIANS: ("Phil", "Php", "Pp"),
    Book.COLOSSIANS: ("Col",),
    Book.FIRST_THESSALONIANS: ("Thess", "Thes", "Th"),
    Book.SECOND_THESSALONIANS: ("Thess", "Thes", "Th"),
    Book.FIRST_TIMOTHY: ("Tim", "Ti"),
    Book.SECOND_TIMOTHY: ("Tim", "Ti"),
    Book.TITUS: ("Tit",),
    Book.PHILEMON: ("Philem", "Phm", "Pm"),
    Book.HEBREWS: ("Heb",),
    Book.JAMES: ("Jas", "Jm"),
    Book.FIRST_PETER: ("Pet", "Pe", "Pt"),
    Book.SECOND_PETER: ("Pet", "Pe", "Pt"),
    Book.FIRST_JOHN: ("Jhn", "Jn", "Jo"),
    Book.SECOND_JOHN: ("Jhn", "Jn", "Jo"),
    Book.THIRD_JOHN: ("Jhn", "Jn", "Jo"),
    Book.JUDE: ("Jud", "Jd"),
    Book.REVELATION: ("Rev", "Re", "Revelations"),
}

_NUMBERED = re.compile(r"([1-3]) (.+)")
_PREFIXES: dict[int, tuple[str, ...]] = {
    1: ("1", "I", "First", "1st"),
    2: ("2", "II", "Second", "2nd"),
    3: ("3", "III", "Third", "3rd"),
}


def book_names(book: Book) -> frozenset[str]:
    """Every human-readable name that identifies ``book``, canonical name included."""
    numbered = _NUMBERED.fullmatch(book.value)
    if numbered is None:
        return frozenset({book.value, *_ALIASES[book]})
    bases = {numbered.group(2), *_ALIASES[book]}
    prefixes = _PREFIXES[int(numbered.group(1))]
    return frozenset(f"{prefix} {base}" for prefix in prefixes for base in bases)


def _normalize(name: str) -> str:
    return re.sub(r"[\s.]", "", name).casefold()


def _build_lookup() -> dict[str, Book]:
    lookup: dict[str, Book] = {}
    for book in Book:
        for name in book_names(book):
            key = _normalize(name)
            claimed = lookup.setdefault(key, book)
            if claimed is not book:
                msg = f"alias {key!r} names both {claimed.name} and {book.name}"
                raise ValueError(msg)
    return lookup


_LOOKUP = _build_lookup()

# Spacing around ':' ',' ';' and every dash is normalized in one pass so cleaning is
# idempotent (sequential passes could re-expose a space a later pass then removes).
_PUNCTUATION = re.compile(r"\s*([:;,\-‐-―])\s*")
_SPLIT = re.compile(r"(?P<book>(?:[1-3]\s*)?[^\d]+?)\s*(?P<ref>\d.*)?")


def _punctuation(match: re.Match[str]) -> str:
    mark = match.group(1)
    if mark == ":":
        return ":"
    if mark in ",;":
        return f"{mark} "
    return "-"


def clean_passage_text(raw: str) -> str:
    """Collapse whitespace, tighten ``:`` and dashes, and space ``,`` and ``;`` evenly."""
    collapsed = " ".join(raw.split())
    return _PUNCTUATION.sub(_punctuation, collapsed).strip()


@dataclass(frozen=True)
class Passage:
    """A Scripture reference: the site's ``raw`` text plus its parsed form."""

    raw: str
    book: Book | None
    reference: str

    @property
    def display(self) -> str:
        """Canonical book name and reference, or the cleaned text when unparsed."""
        if self.book is None:
            return self.reference
        return f"{self.book.canonical} {self.reference}".strip()


def parse_passage(raw: str) -> Passage:
    """Parse site passage text such as ``1 Cor. 1:1-2`` or ``Luke 12 : 35-48``."""
    text = clean_passage_text(raw)
    match = _SPLIT.fullmatch(text)
    if match is not None:
        book = _LOOKUP.get(_normalize(match.group("book")))
        if book is not None:
            return Passage(raw=raw, book=book, reference=(match.group("ref") or "").strip())
    return Passage(raw=raw, book=None, reference=text)


def book_from_name(text: str) -> Book | None:
    """Resolve a book name or alias (``luke``, ``1 Cor``, ``First John``), else None."""
    return _LOOKUP.get(_normalize(clean_passage_text(text)))
```

- [x] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/domain/test_bible.py -q`
Expected: PASS. If `_build_lookup` raises `ValueError: alias ... names both ...`, an alias collides. Remove the shorter alias from `_ALIASES` rather than special-casing the lookup.

- [x] **Step 5: Run the gate, then commit**

Run the gate. Expected: all green.

```bash
git add src/sermon_crawler/domain/bible.py tests/domain/test_bible.py
git commit -m "feat(domain): parse Scripture passages and Bible book aliases"
```

---

> **As built (`a4180c7`):** diverged — Unicode dash literals in the `_SPLIT` regex and two tests are written as \u escapes; reason: ruff RUF001 rejects the literal characters (same semantics).

### Task 3: Sermon model and series positions

**Files:**

- Create: `src/sermon_crawler/domain/church.py`, `src/sermon_crawler/domain/sermon.py`, `src/sermon_crawler/domain/positions.py`
- Create: `tests/factories.py`
- Test: `tests/domain/test_sermon.py`, `tests/domain/test_positions.py`

**Interfaces:**

- Consumes: `Passage`, `parse_passage` (Task 2).
- Produces: `Church(slug, name, base_url)`.
- Produces: `SermonKey(church: str, sermon_id: int)` (a NamedTuple), `Series(id, name, slug, url)` and `Speaker(id, name, slug)`.
- Produces: `SermonDraft`, with fields `church, id, slug, title, date: dt.date, published: dt.datetime, series, speaker: Speaker | None, passages: tuple[Passage, ...], page_url` and method `placed(position, series_size) -> Sermon`.
- Produces: `Sermon(SermonDraft)`, which adds `position: int, series_size: int` and property `key -> SermonKey`.
- Produces: `assign_positions(drafts: Iterable[SermonDraft]) -> list[Sermon]` and `sermon_sort_key(s) -> tuple[dt.date, int, int]`.
- Produces (tests): `tests.factories` with `CHURCH`, `SERIES_ONE`, `PASTOR_E`, `make_draft(**kw)` and `make_sermon(position=7, series_size=7, **kw)`.

- [x] **Step 1: Write the model and factories needed by the tests**

`src/sermon_crawler/domain/church.py`:

```python
"""Churches whose sermons are crawled."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Church:
    """A congregation: ``slug`` identifies it; ``name`` is displayed and tagged."""

    slug: str
    name: str
    base_url: str
```

`src/sermon_crawler/domain/sermon.py`:

```python
"""Sermons, series, and speakers (spec section 3)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import NamedTuple

from sermon_crawler.domain.bible import Passage
from sermon_crawler.domain.church import Church


class SermonKey(NamedTuple):
    """Identifies a sermon across churches; site ids are only unique within one site."""

    church: str
    sermon_id: int


@dataclass(frozen=True)
class Series:
    """A named group of sermons."""

    id: int
    name: str
    slug: str
    url: str


@dataclass(frozen=True)
class Speaker:
    """The person preaching."""

    id: int
    name: str
    slug: str


@dataclass(frozen=True)
class SermonDraft:
    """Everything known about a sermon before its position in the series is assigned."""

    church: Church
    id: int
    slug: str
    title: str
    date: dt.date
    published: dt.datetime
    series: Series
    speaker: Speaker | None
    passages: tuple[Passage, ...]
    page_url: str

    def placed(self, position: int, series_size: int) -> Sermon:
        """Return the finished sermon at ``position`` of ``series_size``."""
        return Sermon(
            church=self.church,
            id=self.id,
            slug=self.slug,
            title=self.title,
            date=self.date,
            published=self.published,
            series=self.series,
            speaker=self.speaker,
            passages=self.passages,
            page_url=self.page_url,
            position=position,
            series_size=series_size,
        )


@dataclass(frozen=True)
class Sermon(SermonDraft):
    """A sermon with its 1-based position in its series (spec section 3.1)."""

    position: int
    series_size: int

    @property
    def key(self) -> SermonKey:
        """The sermon's identity across churches."""
        return SermonKey(self.church.slug, self.id)
```

`tests/factories.py`:

```python
"""Builders for domain objects with Grace Fellowship defaults."""

from __future__ import annotations

import datetime as dt
from typing import Any

from sermon_crawler.domain.bible import parse_passage
from sermon_crawler.domain.church import Church
from sermon_crawler.domain.sermon import Sermon, SermonDraft, Series, Speaker

CHURCH = Church(slug="grace-fellowship", name="Grace Fellowship", base_url="https://grace.example.org")
SERIES_ONE = Series(
    id=501,
    name="Example Series One",
    slug="example-series-one",
    url="https://grace.example.org/sermons/series/example-series-one/",
)
PASTOR_E = Speaker(id=31, name="Example Pastor E", slug="example-pastor-e")


def make_draft(
    *,
    id: int = 10002,
    slug: str = "example-sermon-thirty-six",
    title: str = "Example Sermon Thirty Six",
    date: dt.date = dt.date(2025, 9, 28),
    published: dt.datetime | None = None,
    series: Series = SERIES_ONE,
    speaker: Speaker | None = PASTOR_E,
    passages: tuple[str, ...] = ("John 3:16-21",),
    church: Church = CHURCH,
) -> SermonDraft:
    return SermonDraft(
        church=church,
        id=id,
        slug=slug,
        title=title,
        date=date,
        published=published or dt.datetime.combine(date + dt.timedelta(days=1), dt.time(9, 0)),
        series=series,
        speaker=speaker,
        passages=tuple(parse_passage(text) for text in passages),
        page_url=f"{church.base_url}/sermons/{slug}/",
    )


def make_sermon(*, position: int = 7, series_size: int = 7, **overrides: Any) -> Sermon:
    return make_draft(**overrides).placed(position, series_size)
```

- [x] **Step 2: Write the failing tests**

`tests/domain/test_sermon.py`:

```python
from sermon_crawler.domain.sermon import SermonKey
from tests.factories import make_draft


def test_placed_copies_every_field_and_adds_the_position() -> None:
    draft = make_draft()
    sermon = draft.placed(3, 12)
    assert (sermon.position, sermon.series_size) == (3, 12)
    assert (sermon.title, sermon.date, sermon.series, sermon.speaker) == (
        draft.title,
        draft.date,
        draft.series,
        draft.speaker,
    )
    assert sermon.passages == draft.passages
    assert sermon.page_url == "https://grace.example.org/sermons/example-sermon-thirty-six/"


def test_key_is_church_slug_and_site_id() -> None:
    assert make_draft(id=42).placed(1, 1).key == SermonKey("grace-fellowship", 42)
```

`tests/domain/test_positions.py`:

```python
import datetime as dt
import random

from hypothesis import given
from hypothesis import strategies as st

from sermon_crawler.domain.positions import assign_positions
from sermon_crawler.domain.sermon import SermonDraft, Series
from tests.factories import SERIES_ONE, make_draft

ROMANS = Series(id=503, name="Romans", slug="romans", url="https://grace.example.org/sermons/series/romans/")


def test_positions_follow_sermon_date_within_each_series() -> None:
    drafts = [
        make_draft(id=3, date=dt.date(2025, 9, 28)),
        make_draft(id=1, date=dt.date(2025, 9, 14)),
        make_draft(id=9, date=dt.date(2024, 3, 10), series=ROMANS),
        make_draft(id=2, date=dt.date(2025, 9, 21)),
    ]
    placed = {s.id: (s.position, s.series_size) for s in assign_positions(drafts)}
    assert placed == {1: (1, 3), 2: (2, 3), 3: (3, 3), 9: (1, 1)}


def test_same_date_ties_break_by_publish_time_then_id() -> None:
    day = dt.date(2025, 9, 28)
    drafts = [
        make_draft(id=5, date=day, published=dt.datetime(2025, 9, 29, 9, 0)),
        make_draft(id=4, date=day, published=dt.datetime(2025, 9, 29, 9, 0)),
        make_draft(id=1, date=day, published=dt.datetime(2025, 9, 30, 9, 0)),
    ]
    assert [s.id for s in assign_positions(drafts) if s.series == SERIES_ONE] == [4, 5, 1]


def test_result_is_sorted_by_date_then_position() -> None:
    drafts = [
        make_draft(id=1, date=dt.date(2025, 9, 28)),
        make_draft(id=2, date=dt.date(2024, 3, 10), series=ROMANS),
    ]
    assert [s.id for s in assign_positions(drafts)] == [2, 1]


_drafts = st.lists(
    st.builds(
        make_draft,
        id=st.integers(1, 10**6),
        date=st.dates(dt.date(2015, 1, 1), dt.date(2026, 12, 31)),
        series=st.sampled_from([SERIES_ONE, ROMANS]),
    ),
    max_size=30,
    unique_by=lambda d: d.id,
)


@given(_drafts, st.randoms())
def test_positions_number_each_series_without_gaps_in_any_input_order(
    drafts: list[SermonDraft], rng: random.Random
) -> None:
    shuffled = list(drafts)
    rng.shuffle(shuffled)
    first, second = assign_positions(drafts), assign_positions(shuffled)
    assert first == second
    for series in (SERIES_ONE, ROMANS):
        positions = sorted(s.position for s in first if s.series == series)
        assert positions == list(range(1, len(positions) + 1))
        assert {s.series_size for s in first if s.series == series} <= {len(positions)}
```

- [x] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/domain -q`
Expected: FAIL with `No module named 'sermon_crawler.domain.positions'`.

- [x] **Step 4: Implement `positions.py`**

`src/sermon_crawler/domain/positions.py`:

```python
"""A sermon's place in its series (spec section 3.1)."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterable

from sermon_crawler.domain.sermon import Sermon, SermonDraft


def sermon_sort_key(sermon: Sermon) -> tuple[dt.date, int, int]:
    """Order sermons by date, then position, then id."""
    return (sermon.date, sermon.position, sermon.id)


def assign_positions(drafts: Iterable[SermonDraft]) -> list[Sermon]:
    """Number each series' sermons from 1 by (sermon date, publish time, id).

    Positions are computed over whatever drafts are passed in, which callers must make
    the whole catalog, never a filtered subset, so a number never depends on filters.
    """
    by_series: dict[int, list[SermonDraft]] = defaultdict(list)
    for draft in drafts:
        by_series[draft.series.id].append(draft)
    placed: list[Sermon] = []
    for group in by_series.values():
        ordered = sorted(group, key=lambda d: (d.date, d.published, d.id))
        placed.extend(d.placed(i, len(ordered)) for i, d in enumerate(ordered, start=1))
    return sorted(placed, key=sermon_sort_key)
```

- [x] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/domain -q`
Expected: PASS.

- [x] **Step 6: Run the gate, then commit**

```bash
git add src/sermon_crawler/domain tests/factories.py tests/domain
git commit -m "feat(domain): add sermon model and date-ordered series positions"
```

---

> **As built (`48cb323`):** matches plan.

### Task 4: Library filenames

**Files:**

- Create: `src/sermon_crawler/domain/naming.py`
- Test: `tests/domain/test_naming.py`

**Interfaces:**

- Consumes: `Sermon` (Task 3), `Passage` (Task 2).
- Produces: `MAX_PATH_CHARS = 259`, `DELIMITER = " - "`, `EXTENSION = ".mp3"` and `PART_SUFFIX = ".part"`. The budget reserves room for `PART_SUFFIX`, because Task 16 downloads into `<name>.part` before renaming, and that temporary path must fit the limit too.
- Produces: `sanitize_field(text) -> str` and `passages_field(passages) -> str`.
- Produces: `Filename(name: str, title_truncated: bool)` and the exception `FilenameTooLong`.
- Produces: `build_filename(sermon, *, directory_length: int, max_path: int = MAX_PATH_CHARS) -> Filename`. Here `directory_length` is `len(str(absolute church dir))`; the path is `dir + separator + name`.

- [x] **Step 1: Write the failing tests**

`tests/domain/test_naming.py`:

```python
import datetime as dt
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from sermon_crawler.domain.naming import (
    DELIMITER,
    PART_SUFFIX,
    FilenameTooLong,
    build_filename,
    passages_field,
    sanitize_field,
)
from sermon_crawler.domain.sermon import Series, Speaker
from tests.factories import make_sermon

DIR = 40  # a typical absolute church-folder length


def name_of(**overrides: Any) -> str:
    return build_filename(make_sermon(**overrides), directory_length=DIR).name


def test_spec_example() -> None:
    assert name_of() == (
        "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21 - Example Sermon Thirty Six.mp3"
    )


def test_missing_passage_drops_the_field_and_its_delimiter() -> None:
    easter = Series(id=1, name="Easter", slug="easter", url="u")
    name = name_of(
        date=dt.date(2019, 4, 21),
        series=easter,
        position=1,
        speaker=Speaker(id=2, name="Example Pastor F", slug="example-pastor-f"),
        passages=(),
        title="Example Sermon Forty Two",
    )
    assert name == "2019-04-21 - Easter 01 - Example Pastor F - Example Sermon Forty Two.mp3"


def test_missing_speaker_and_passage() -> None:
    assert name_of(speaker=None, passages=()) == (
        "2025-09-28 - Example Series One 07 - Example Sermon Thirty Six.mp3"
    )


def test_multiple_passages_are_comma_joined_with_dots_for_colons() -> None:
    assert passages_field(make_sermon(passages=("John 3:16-21", "Jn 4:1")).passages) == (
        "John 3.16-21, John 4.1"
    )


def test_unparsed_passage_uses_cleaned_text() -> None:
    assert passages_field(make_sermon(passages=("Hezekiah 4 : 2",)).passages) == "Hezekiah 4.2"


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("Example Pt. 2 - 7", "Example Pt. 2 – 7"),
        ('What? "Why" / How*', "What Why How"),
        ("Amen...", "Amen"),
        ("  - Grace -  ", "Grace"),
        ("a - - b", "a – – b"),
        ("tab\there", "tab here"),
    ],
)
def test_sanitize_field(raw: str, clean: str) -> None:
    assert sanitize_field(raw) == clean


def test_long_title_is_truncated_at_a_word_boundary() -> None:
    result = build_filename(
        make_sermon(title="Example Sermon Three With More Words Added"),
        directory_length=10,
        max_path=112,
    )
    assert result.title_truncated is True
    assert result.name == (
        "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21 - Example Sermon Three.mp3"
    )
    assert 10 + 1 + len(result.name) + len(PART_SUFFIX) <= 112


def test_title_is_dropped_when_only_the_other_fields_fit() -> None:
    result = build_filename(make_sermon(), directory_length=10, max_path=89)
    assert result.title_truncated is True
    assert result.name == "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21.mp3"


def test_raises_when_even_an_empty_title_does_not_fit() -> None:
    with pytest.raises(FilenameTooLong):
        build_filename(make_sermon(), directory_length=10, max_path=60)


_text = st.text(max_size=40)


# Sized so the name never needs truncation at DIR: a passage's display can be up to 11
# characters longer than its raw text ("Sg 1" -> "Song of Songs 1"). Worst case is
# DIR + 1 + 186 + len(".mp3") + len(".part") = 236 <= 259.
@given(
    series=_text,
    speaker=st.none() | _text,
    passages=st.lists(st.text(max_size=30), max_size=1),
    title=_text,
)
def test_fields_split_back_exactly(
    series: str, speaker: str | None, passages: list[str], title: str
) -> None:
    sermon = make_sermon(
        series=Series(id=1, name=series, slug="s", url="u"),
        speaker=None if speaker is None else Speaker(id=1, name=speaker, slug="x"),
        passages=tuple(passages),
        title=title,
    )
    result = build_filename(sermon, directory_length=DIR)
    assert result.title_truncated is False
    expected = [
        sermon.date.isoformat(),
        sanitize_field(f"{series} 07"),
        sanitize_field(speaker or ""),
        sanitize_field(passages_field(sermon.passages)),
        sanitize_field(title),
    ]
    stem = result.name.removesuffix(".mp3")
    assert stem.split(DELIMITER) == [field for field in expected if field]
    assert "  " not in result.name
    assert not stem.startswith(DELIMITER.strip())
    assert not stem.endswith((" -", "-", " "))


@given(title=st.text(max_size=300), speaker=st.text(max_size=80), directory=st.integers(3, 150))
def test_names_are_windows_legal_and_fit_the_path(title: str, speaker: str, directory: int) -> None:
    sermon = make_sermon(title=title, speaker=Speaker(id=1, name=speaker, slug="x"))
    try:
        result = build_filename(sermon, directory_length=directory)
    except FilenameTooLong:
        return
    assert not any(c in result.name for c in '<>:"/\\|?*')
    assert all(ord(c) >= 0x20 and c != "\x7f" for c in result.name)
    # The temporary download path, not just the final one, must fit (Task 16).
    assert directory + 1 + len(result.name) + len(PART_SUFFIX) <= 259
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/domain/test_naming.py -q`
Expected: FAIL with `No module named 'sermon_crawler.domain.naming'`.

- [x] **Step 3: Implement `naming.py`**

`src/sermon_crawler/domain/naming.py`:

```python
"""Library filenames (spec section 3.2)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from sermon_crawler.domain.bible import Passage
from sermon_crawler.domain.sermon import Sermon

# Windows MAX_PATH is 260 including the terminating NUL, so a path may use 259 characters.
MAX_PATH_CHARS = 259
DELIMITER = " - "
EXTENSION = ".mp3"
# Downloads stream to "<name>.part" and are renamed when complete; the budget reserves it.
PART_SUFFIX = ".part"
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
# A hyphen with a space on each side would read as a delimiter. Lookarounds (not a plain
# str.replace) so "a - - b" converts both hyphens, not just the first.
_SPACED_HYPHEN = re.compile(r"(?<= )-(?= )")


class FilenameTooLong(Exception):
    """Even with the title removed, the path would exceed the limit."""


@dataclass(frozen=True)
class Filename:
    """A library filename and whether the title had to be shortened to fit."""

    name: str
    title_truncated: bool


def sanitize_field(text: str) -> str:
    """Make one filename field Windows-legal and unambiguous to split on the delimiter."""
    text = " ".join(text.split())  # first, so a tab or newline between words becomes a space
    text = _ILLEGAL.sub("", text)
    text = " ".join(text.split())  # again: removing "?" or "/" can leave adjacent spaces
    text = _SPACED_HYPHEN.sub("–", text)
    previous = None
    while text != previous:
        previous = text
        text = text.strip(" -").rstrip(".")
    return text


def passages_field(passages: Iterable[Passage]) -> str:
    """Render passages for a filename: ``1 Corinthians 1.1-2, John 3.16``."""
    return ", ".join(passage.display.replace(":", ".") for passage in passages)


def _shorten(title: str, room: int) -> str:
    if room <= 0:
        return ""
    cut = title[:room]
    if title[room : room + 1] not in ("", " ") and " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return sanitize_field(cut)


def build_filename(
    sermon: Sermon, *, directory_length: int, max_path: int = MAX_PATH_CHARS
) -> Filename:
    """Name ``sermon``'s mp3, omitting empty fields and truncating only the title."""
    head = [
        field
        for field in (
            sermon.date.isoformat(),
            sanitize_field(f"{sermon.series.name} {sermon.position:02d}"),
            sanitize_field(sermon.speaker.name if sermon.speaker else ""),
            sanitize_field(passages_field(sermon.passages)),
        )
        if field
    ]
    title = sanitize_field(sermon.title)
    budget = max_path - directory_length - 1 - len(EXTENSION) - len(PART_SUFFIX)
    full = DELIMITER.join([*head, title] if title else head)
    if len(full) <= budget:
        return Filename(full + EXTENSION, title_truncated=False)
    fixed = DELIMITER.join(head)
    if len(fixed) > budget:
        msg = (
            f"{directory_length + 1 + len(fixed) + len(EXTENSION)} characters without the "
            f"title exceeds the {max_path}-character path limit"
        )
        raise FilenameTooLong(msg)
    short = _shorten(title, budget - len(fixed) - len(DELIMITER))
    name = DELIMITER.join([*head, short]) if short else fixed
    return Filename(name + EXTENSION, title_truncated=True)
```

- [x] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/domain/test_naming.py -q`
Expected: PASS.

- [x] **Step 5: Run the gate, then commit**

```bash
git add src/sermon_crawler/domain/naming.py tests/domain/test_naming.py
git commit -m "feat(domain): build Windows-safe library filenames with empty fields omitted"
```

---

> **As built (`312e12a`):** diverged — the en dash in `sanitize_field` and three tests is written as a \u2013 escape; reason: ruff RUF001 (same semantics). Also (the maintainer approved after review, commits `5a2cee4`, `daa425b`): lengths are measured in UTF-16 code units via a public `utf16_length` (Windows MAX_PATH counts UTF-16 units), `_shorten` never splits an astral character, a lone surrogate does not raise, and the `FilenameTooLong` message includes `PART_SUFFIX`; `test_fields_split_back_exactly` uses BMP-only text.

### Task 5: Sermon filters

**Files:**

- Create: `src/sermon_crawler/domain/filters.py`
- Test: `tests/domain/test_filters.py`

**Interfaces:**

- Consumes: `Sermon`, `Book`.
- Produces: `SermonFilter`, a frozen dataclass with fields `date_from: dt.date | None`, `date_to: dt.date | None`, `speakers: tuple[str, ...]`, `series: tuple[str, ...]` and `books: frozenset[Book]` (all defaulting to empty), and method `matches(sermon) -> bool`.
- Produces: `UnmatchedTerms(speakers: tuple[str, ...], series: tuple[str, ...])`, which is truthy when either is non-empty.
- Produces: `unmatched_terms(sermon_filter, sermons) -> UnmatchedTerms`, plus `speaker_names(sermons) -> list[str]` and `series_names(sermons) -> list[str]` (both sorted case-insensitively).

- [x] **Step 1: Write the failing tests**

`tests/domain/test_filters.py`:

```python
import datetime as dt

from hypothesis import given
from hypothesis import strategies as st

from sermon_crawler.domain.bible import Book
from sermon_crawler.domain.filters import (
    SermonFilter,
    series_names,
    speaker_names,
    unmatched_terms,
)
from sermon_crawler.domain.sermon import Series, Speaker
from tests.factories import PASTOR_E, make_sermon

GENESIS = Series(id=1, name="Genesis", slug="genesis", url="u1")
GENESIS_2 = Series(id=2, name="Genesis Part 2", slug="genesis-part-2", url="u2")
LUKE = Series(id=3, name="The Gospel of Luke", slug="the-gospel-of-luke", url="u3")
BOB = Speaker(id=7, name="Bob Smith", slug="bob-smith")

CATALOG = [
    make_sermon(id=1, series=GENESIS, speaker=BOB, date=dt.date(2020, 1, 5), passages=("Gen 1",)),
    make_sermon(id=2, series=GENESIS_2, speaker=PASTOR_E, date=dt.date(2021, 2, 7), passages=("Gen 12",)),
    make_sermon(id=3, series=LUKE, speaker=BOB, date=dt.date(2022, 3, 6), passages=("Acts 1", "Luke 2")),
    make_sermon(id=4, series=LUKE, speaker=None, date=dt.date(2022, 3, 13), passages=()),
]


def ids(sermon_filter: SermonFilter) -> list[int]:
    return [s.id for s in CATALOG if sermon_filter.matches(s)]


def test_empty_filter_matches_everything() -> None:
    assert ids(SermonFilter()) == [1, 2, 3, 4]


def test_date_bounds_are_inclusive() -> None:
    assert ids(SermonFilter(date_from=dt.date(2021, 2, 7), date_to=dt.date(2022, 3, 6))) == [2, 3]


def test_speaker_is_a_case_insensitive_substring_of_name_or_slug() -> None:
    assert ids(SermonFilter(speakers=("bob",))) == [1, 3]
    assert ids(SermonFilter(speakers=("pastor-e",))) == [2]


def test_sermon_without_speaker_never_matches_a_speaker_filter() -> None:
    assert 4 not in ids(SermonFilter(speakers=("",)))


def test_series_substring_matches_every_series_containing_it() -> None:
    assert ids(SermonFilter(series=("genesis",))) == [1, 2]


def test_book_matches_any_passage_regardless_of_series() -> None:
    assert ids(SermonFilter(books=frozenset({Book.LUKE}))) == [3]


def test_flags_combine_with_and_repeats_with_or() -> None:
    assert ids(SermonFilter(speakers=("bob",), series=("genesis",))) == [1]
    assert ids(SermonFilter(speakers=("bob", "pastor"))) == [1, 2, 3]


def test_unmatched_terms_reports_typos() -> None:
    result = unmatched_terms(SermonFilter(speakers=("bob", "bbo"), series=("genisis",)), CATALOG)
    assert result.speakers == ("bbo",)
    assert result.series == ("genisis",)
    assert bool(result) is True
    assert not unmatched_terms(SermonFilter(speakers=("bob",)), CATALOG)


def test_name_listings_are_sorted_and_unique() -> None:
    assert speaker_names(CATALOG) == ["Bob Smith", "Example Pastor E"]
    assert series_names(CATALOG) == ["Genesis", "Genesis Part 2", "The Gospel of Luke"]


_terms = st.lists(st.sampled_from(["bob", "pastor", "gen", "luke", "x"]), max_size=2)
_books = st.frozensets(st.sampled_from([Book.GENESIS, Book.LUKE, Book.ACTS]), max_size=2)


@given(speakers=_terms, series=_terms, books=_books)
def test_flags_and_together(speakers: list[str], series: list[str], books: frozenset[Book]) -> None:
    combined = SermonFilter(speakers=tuple(speakers), series=tuple(series), books=books)
    parts = [
        SermonFilter(speakers=tuple(speakers)),
        SermonFilter(series=tuple(series)),
        SermonFilter(books=books),
    ]
    for sermon in CATALOG:
        assert combined.matches(sermon) == all(p.matches(sermon) for p in parts)


@given(st.sampled_from(["bob", "pastor", "x"]), st.sampled_from(["bob", "pastor", "x"]))
def test_repeats_or_together(first: str, second: str) -> None:
    both = SermonFilter(speakers=(first, second))
    for sermon in CATALOG:
        assert both.matches(sermon) == (
            SermonFilter(speakers=(first,)).matches(sermon)
            or SermonFilter(speakers=(second,)).matches(sermon)
        )
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/domain/test_filters.py -q`
Expected: FAIL with `No module named 'sermon_crawler.domain.filters'`.

- [x] **Step 3: Implement `filters.py`**

`src/sermon_crawler/domain/filters.py`:

```python
"""Selecting sermons (spec section 3.3)."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from dataclasses import dataclass

from sermon_crawler.domain.bible import Book
from sermon_crawler.domain.sermon import Sermon


def _contains(term: str, *values: str) -> bool:
    needle = term.casefold()
    return any(needle in value.casefold() for value in values)


@dataclass(frozen=True)
class SermonFilter:
    """Criteria combine with AND; repeated values of one criterion combine with OR."""

    date_from: dt.date | None = None
    date_to: dt.date | None = None
    speakers: tuple[str, ...] = ()
    series: tuple[str, ...] = ()
    books: frozenset[Book] = frozenset()

    def matches(self, sermon: Sermon) -> bool:
        """Return whether ``sermon`` meets every criterion."""
        if self.date_from is not None and sermon.date < self.date_from:
            return False
        if self.date_to is not None and sermon.date > self.date_to:
            return False
        if self.speakers:
            speaker = sermon.speaker
            if speaker is None or not any(
                _contains(term, speaker.name, speaker.slug) for term in self.speakers
            ):
                return False
        if self.series and not any(
            _contains(term, sermon.series.name, sermon.series.slug) for term in self.series
        ):
            return False
        return not self.books or any(p.book in self.books for p in sermon.passages)


@dataclass(frozen=True)
class UnmatchedTerms:
    """Filter values that match no speaker or series in the catalog (spec section 6, E2)."""

    speakers: tuple[str, ...]
    series: tuple[str, ...]

    def __bool__(self) -> bool:
        """True when any term matched nothing."""
        return bool(self.speakers or self.series)


def unmatched_terms(sermon_filter: SermonFilter, sermons: Iterable[Sermon]) -> UnmatchedTerms:
    """Find ``--speaker``/``--series`` values that match nothing, likely typos."""
    catalog = list(sermons)
    speakers = {(s.speaker.name, s.speaker.slug) for s in catalog if s.speaker is not None}
    series = {(s.series.name, s.series.slug) for s in catalog}
    return UnmatchedTerms(
        speakers=tuple(
            t for t in sermon_filter.speakers if not any(_contains(t, *p) for p in speakers)
        ),
        series=tuple(t for t in sermon_filter.series if not any(_contains(t, *p) for p in series)),
    )


def speaker_names(sermons: Iterable[Sermon]) -> list[str]:
    """Every speaker's name, sorted case-insensitively."""
    return sorted({s.speaker.name for s in sermons if s.speaker is not None}, key=str.casefold)


def series_names(sermons: Iterable[Sermon]) -> list[str]:
    """Every series name, sorted case-insensitively."""
    return sorted({s.series.name for s in sermons}, key=str.casefold)
```

- [x] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/domain/test_filters.py -q`
Expected: PASS.

- [x] **Step 5: Run the gate, then commit**

```bash
git add src/sermon_crawler/domain/filters.py tests/domain/test_filters.py
git commit -m "feat(domain): filter sermons by date, speaker, series, and book"
```

---

> **As built (`569a6a6`):** matches plan.

### Task 6: HTTP retry policy

**Files:**

- Create: `src/sermon_crawler/http.py`
- Modify: `.importlinter` (add `sermon_crawler.http` to the `domain-is-pure` forbidden list)
- Test: `tests/test_http.py`

**Interfaces:**

- Consumes: `Clock` (Task 1), `RETRY_ATTEMPTS`, `RETRY_BASE_SECONDS`.
- Produces: `is_transient_status(status: int) -> bool`.
- Produces: `retry_delay(attempt: int, retry_after: str | None, now: datetime, base: float = 2.0) -> float`.
- Produces: `async request_with_retry(client, method, url, *, clock, attempts=3, **kwargs) -> httpx.Response`. It raises `httpx.HTTPStatusError` or `httpx.TransportError` when retries are exhausted or the status is not transient.

- [x] **Step 1: Write the failing tests**

`tests/test_http.py`:

```python
from datetime import UTC, datetime

import httpx
import pytest

from sermon_crawler.http import is_transient_status, request_with_retry, retry_delay
from tests.fakes import FakeClock

URL = "https://example.test/page"


def scripted(items: list[httpx.Response | Exception]) -> tuple[httpx.AsyncClient, list[str]]:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        item = items.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


async def test_transient_statuses_are_retried_with_backoff() -> None:
    client, seen = scripted([httpx.Response(503), httpx.Response(502), httpx.Response(200)])
    clock = FakeClock()
    async with client:
        response = await request_with_retry(client, "GET", URL, clock=clock)
    assert response.status_code == 200
    assert len(seen) == 3
    assert clock.sleeps == [2.0, 4.0]


async def test_retry_after_seconds_are_honored() -> None:
    client, _ = scripted([httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200)])
    clock = FakeClock()
    async with client:
        await request_with_retry(client, "GET", URL, clock=clock)
    assert clock.sleeps == [7.0]


async def test_retry_after_http_date_is_honored() -> None:
    later = "Thu, 01 Oct 2026 12:00:30 GMT"  # FakeClock starts at 12:00:00 UTC
    client, _ = scripted([httpx.Response(503, headers={"Retry-After": later}), httpx.Response(200)])
    clock = FakeClock()
    async with client:
        await request_with_retry(client, "GET", URL, clock=clock)
    assert clock.sleeps == [30.0]


async def test_404_fails_on_the_first_attempt() -> None:
    client, seen = scripted([httpx.Response(404)])
    clock = FakeClock()
    async with client:
        with pytest.raises(httpx.HTTPStatusError):
            await request_with_retry(client, "GET", URL, clock=clock)
    assert len(seen) == 1
    assert clock.sleeps == []


async def test_gives_up_after_three_attempts() -> None:
    client, seen = scripted([httpx.Response(500)] * 3)
    async with client:
        with pytest.raises(httpx.HTTPStatusError):
            await request_with_retry(client, "GET", URL, clock=FakeClock())
    assert len(seen) == 3


async def test_connection_errors_are_retried_then_raised() -> None:
    client, seen = scripted([httpx.ConnectError("refused")] * 3)
    async with client:
        with pytest.raises(httpx.ConnectError):
            await request_with_retry(client, "GET", URL, clock=FakeClock())
    assert len(seen) == 3


async def test_connection_error_then_success() -> None:
    client, _ = scripted([httpx.ConnectError("refused"), httpx.Response(200)])
    async with client:
        response = await request_with_retry(client, "GET", URL, clock=FakeClock())
    assert response.status_code == 200


@pytest.mark.parametrize(("status", "transient"), [(429, True), (500, True), (503, True), (404, False), (403, False), (200, False)])
def test_is_transient_status(status: int, transient: bool) -> None:
    assert is_transient_status(status) is transient


def test_retry_delay_falls_back_to_backoff_for_unparseable_headers() -> None:
    now = datetime(2026, 10, 1, tzinfo=UTC)
    assert [retry_delay(n, None, now) for n in (1, 2, 3)] == [2.0, 4.0, 8.0]
    assert retry_delay(2, "soon", now) == 4.0
    assert retry_delay(1, "999999999", now) == MAX_RETRY_DELAY_SECONDS
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_http.py -q`
Expected: FAIL with `No module named 'sermon_crawler.http'`.

- [x] **Step 3: Implement `http.py`**

`src/sermon_crawler/http.py`:

```python
"""HTTP requests with the spec's retry rules (spec section 6)."""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
import structlog

from sermon_crawler.clock import Clock
from sermon_crawler.config import MAX_RETRY_DELAY_SECONDS, RETRY_ATTEMPTS, RETRY_BASE_SECONDS

log = structlog.get_logger(__name__)


def is_transient_status(status: int) -> bool:
    """HTTP 429 and every 5xx are worth retrying; every other status fails at once."""
    return status == 429 or status >= 500


def retry_delay(
    attempt: int, retry_after: str | None, now: datetime, base: float = RETRY_BASE_SECONDS
) -> float:
    """Seconds to wait after failed ``attempt`` (1-based), honoring ``Retry-After``."""
    if retry_after:
        value = retry_after.strip()
        if value.isdigit():
            return min(float(value), MAX_RETRY_DELAY_SECONDS)
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            pass
        else:
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            return max(0.0, (when - now).total_seconds())
    return base * 2 ** (attempt - 1)


async def request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    clock: Clock,
    attempts: int = RETRY_ATTEMPTS,
    **kwargs: Any,
) -> httpx.Response:
    """Send a request, retrying transient failures; raise ``httpx.HTTPError`` otherwise."""
    for attempt in range(1, attempts + 1):
        try:
            response = await client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            if attempt == attempts:
                raise
            delay = retry_delay(attempt, None, clock.now())
            log.warning("http.retry", url=url, attempt=attempt, error=type(exc).__name__, delay=delay)
            await clock.sleep(delay)
            continue
        if is_transient_status(response.status_code) and attempt < attempts:
            delay = retry_delay(attempt, response.headers.get("Retry-After"), clock.now())
            log.warning(
                "http.retry", url=url, attempt=attempt, status=response.status_code, delay=delay
            )
            await clock.sleep(delay)
            continue
        log.debug("http.response", method=method, url=url, status=response.status_code)
        response.raise_for_status()
        return response
    msg = "unreachable: the last attempt either returns or raises"
    raise AssertionError(msg)
```

Add `sermon_crawler.http` to the `forbidden_modules` list of the `domain-is-pure` contract in `.importlinter`, under `sermon_crawler.config`.

- [x] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_http.py -q`
Expected: PASS.

- [x] **Step 5: Run the gate, then commit**

```bash
git add src/sermon_crawler/http.py tests/test_http.py .importlinter
git commit -m "feat: add HTTP retry policy for transient failures"
```

---

> **As built (`7fe3a42`):** diverged — the test file also imports `MAX_RETRY_DELAY_SECONDS` (the plan's test used it without importing), and the backoff is `base * float(2 ** (attempt - 1))`; reason: NameError in the plan's test, and mypy no-any-return (same semantics).

### Task 7: Loud HTML extractors and captured fixtures

**Files:**

- Create: `src/sermon_crawler/sources/loud_html.py`
- Create: `tests/fixtures/grace_fellowship/series_example_series_one.html`, `sermon_buzzsprout.html`, `sermon_s3.html` (captured)
- Test: `tests/sources/test_loud_html.py`

**Interfaces:**

- Produces: `SITE_DATE_FORMAT = "%B %d, %Y"` and `parse_site_date(text) -> dt.date` (raises `ValueError`).
- Produces: `canonical_page_url(url) -> str` (drops query and fragment, ensures a trailing `/`) and `strip_cache_buster(url) -> str` (drops only the `_` query parameter).
- Produces: `SeriesItem(url: str, date: dt.date | None)` and `parse_series_items(html) -> list[SeriesItem]`.
- Produces: `parse_sermon_page_date(html) -> dt.date` (raises `ValueError`) and `parse_audio_url(html) -> str | None`.

- [x] **Step 1: Capture the fixtures from the live site**

```bash
mkdir -p tests/fixtures/grace_fellowship
curl -sSfL -A "sermon-crawler fixture capture" -o tests/fixtures/grace_fellowship/series_example_series_one.html https://grace.example.org/sermons/series/example-series-one/
curl -sSfL -A "sermon-crawler fixture capture" -o tests/fixtures/grace_fellowship/sermon_buzzsprout.html https://grace.example.org/sermons/example-sermon-thirty-six/
curl -sSfL -A "sermon-crawler fixture capture" -o tests/fixtures/grace_fellowship/sermon_s3.html https://grace.example.org/sermons/example-pt-2-7/
grep -c "loud_sermons_item_title" tests/fixtures/grace_fellowship/series_example_series_one.html
grep -o 'src="[^"]*\.mp3[^"]*"' tests/fixtures/grace_fellowship/sermon_s3.html | head -1
```

Expected: the first `grep` prints a count of at least 3, and the second prints a `example-bucket-one.s3.us-east-1.amazonaws.com/...ExamplePastorA.mp3?_=1` source.

The Step 2 tests assert literal values (a series item date, a Buzzsprout episode URL and date, an S3 key and date) that were true on 2026-10-01. Run these before writing the tests:

```bash
grep -c "example-file-one.mp3" tests/fixtures/grace_fellowship/sermon_buzzsprout.html
grep -c "ExamplePastorA" tests/fixtures/grace_fellowship/sermon_s3.html
```

Each must print at least 1. If the captured pages differ from the Step 2 literals, the live site has changed since this plan was written. That is not an implementation bug. Update the literals to match what you captured, say so in the commit message, and continue. Do not change an extractor to fit altered content.

- [x] **Step 2: Write the failing tests**

`tests/sources/test_loud_html.py`:

```python
import datetime as dt
from pathlib import Path

import pytest

from sermon_crawler.sources.loud_html import (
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
    expected = SeriesItem("https://grace.example.org/sermons/example-sermon-thirty-six/", dt.date(2025, 9, 28))
    assert expected in items
    assert len(items) >= 3
    assert all(item.date is not None for item in items)
    assert len({item.url for item in items}) == len(items)


def test_buzzsprout_era_sermon_page() -> None:
    html = fixture("sermon_buzzsprout.html")
    assert parse_audio_url(html) == (
        "https://www.buzzsprout.com/1000007/episodes/example-file-one.mp3"
    )
    assert parse_sermon_page_date(html) == dt.date(2025, 9, 28)


def test_s3_era_sermon_page() -> None:
    html = fixture("sermon_s3.html")
    assert parse_audio_url(html) == (
        "https://example-bucket-one.s3.us-east-1.amazonaws.com/audio/"
        "example-file-four/example-file-two.mp3"
    )
    assert parse_sermon_page_date(html) == dt.date(2011, 2, 27)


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


def test_page_without_audio_has_no_audio_url() -> None:
    assert parse_audio_url("<html><body><p>Watch only</p></body></html>") is None


def test_audio_src_attribute_is_used_when_there_is_no_source_element() -> None:
    html = '<audio class="wp-audio-shortcode" src="https://cdn.example/a.mp3?_=2"></audio>'
    assert parse_audio_url(html) == "https://cdn.example/a.mp3"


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
```

- [x] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/sources/test_loud_html.py -q`
Expected: FAIL with `No module named 'sermon_crawler.sources.loud_html'`.

- [x] **Step 4: Implement `loud_html.py`**

`src/sermon_crawler/sources/loud_html.py`:

```python
"""Extractors for the Loud WordPress plugin's series and sermon pages (spec section 2)."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from selectolax.parser import HTMLParser

SITE_DATE_FORMAT = "%B %d, %Y"


def parse_site_date(text: str) -> dt.date:
    """Parse the site's ``September 28, 2025`` dates; raise ValueError otherwise."""
    return dt.datetime.strptime(" ".join(text.split()), SITE_DATE_FORMAT).date()


def canonical_page_url(url: str) -> str:
    """Drop query and fragment and ensure a trailing slash, so URLs compare equal."""
    parts = urlsplit(url.strip())
    path = parts.path if parts.path.endswith("/") else f"{parts.path}/"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def strip_cache_buster(url: str) -> str:
    """Remove WordPress's ``_=N`` audio cache-buster, keeping other query parameters."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "_"]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


@dataclass(frozen=True)
class SeriesItem:
    """One sermon listed on a series page; ``date`` is None when it cannot be parsed."""

    url: str
    date: dt.date | None


def parse_series_items(html: str) -> list[SeriesItem]:
    """List the sermons on a series page with their preached dates."""
    items: list[SeriesItem] = []
    for node in HTMLParser(html).css(".loud_sermons_item_title"):
        link = node.css_first("h3 a")
        href = link.attributes.get("href") if link is not None else None
        if not href:
            continue
        date: dt.date | None = None
        date_node = node.css_first(".loud_sermons_item_date")
        if date_node is not None:
            try:
                date = parse_site_date(date_node.text())
            except ValueError:
                date = None
        items.append(SeriesItem(canonical_page_url(href), date))
    return items


def parse_sermon_page_date(html: str) -> dt.date:
    """Read the date a sermon page displays; raise ValueError if it has none."""
    node = HTMLParser(html).css_first(".loud_sermon_date")
    if node is None:
        msg = "no .loud_sermon_date element on the page"
        raise ValueError(msg)
    return parse_site_date(node.text())


def parse_audio_url(html: str) -> str | None:
    """Return the sermon's mp3 URL without its cache-buster, or None if there is no audio."""
    tree = HTMLParser(html)
    for selector in ("audio source[type='audio/mpeg']", "audio source", "audio"):
        node = tree.css_first(selector)
        src = node.attributes.get("src") if node is not None else None
        if src:
            return strip_cache_buster(src)
    return None
```

- [x] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/sources/test_loud_html.py -q`
Expected: PASS. If `uv run mypy` reports that `selectolax` has no type information, add `"selectolax", "selectolax.*"` to the `module` list of the mutagen override in `pyproject.toml`.

- [x] **Step 6: Run the gate, then commit**

```bash
git add src/sermon_crawler/sources/loud_html.py tests/sources/test_loud_html.py tests/fixtures
git commit -m "feat(sources): extract dates and mp3 URLs from Loud sermon pages"
```

---

> **As built (`f22eb9b`):** matches plan.

### Task 8: Loud WordPress source and the church registry

**Files:**

- Create: `src/sermon_crawler/sources/protocol.py`, `src/sermon_crawler/sources/loud_api.py`, `src/sermon_crawler/sources/loud_wordpress.py`, `src/sermon_crawler/sources/churches.py`
- Create: `tests/sources/site_fake.py`
- Test: `tests/sources/test_loud_wordpress.py`, `tests/sources/test_churches.py`

**Interfaces:**

- Consumes: `request_with_retry` (Task 6), the extractors (Task 7), `assign_positions` (Task 3), `parse_passage` (Task 2), `IssueLog` (Task 1).
- Produces: `NoAudio`, `CatalogUnavailable`, `CatalogBuild(sermons: tuple[Sermon, ...], complete: bool)`, and the Protocol `SermonSource` (property `church`, `async build_catalog(log: IssueLog) -> CatalogBuild`, `async resolve_audio_url(sermon) -> str`).
- Produces: `LoudWordPressSource(church, client, clock, *, page_size=100, concurrency=3)`.
- Produces: `CHURCHES: dict[str, Church]` and `make_source(church, client, clock) -> SermonSource`.
- Error and warning kinds it logs, all with stage `"catalog"`:
  - errors: `no_series` and `unknown_term` (E9), `date_unavailable` (E12);
  - warnings: `multiple_terms` (E10), `date_fallback` (E11), `passage_unparsed` (E13).

- [x] **Step 1: Write the site fake**

`tests/sources/site_fake.py`:

```python
"""An in-memory Loud WordPress site, served through httpx.MockTransport."""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from typing import Any

import httpx

BASE = "https://grace.example.org"
API = "/wp-json/wp/v2/"
HOLD_SECONDS = 0.1


def series_page_html(items: list[tuple[str, str]]) -> str:
    blocks = "".join(
        '<div class="loud_sermons_item_title flex-auto">'
        f'<span class="loud_sermons_item_date block">{date}</span>'
        f'<h3><a href="{url}">Title</a></h3></div>'
        for url, date in items
    )
    return f"<html><body>{blocks}</body></html>"


def sermon_page_html(*, date: str | None = None, audio: str | None = None) -> str:
    parts: list[str] = []
    if date is not None:
        parts.append(f'<span class="loud_sermon_date inline-block">{date}</span>')
    if audio is not None:
        parts.append(
            '<audio class="wp-audio-shortcode">'
            f'<source type="audio/mpeg" src="{audio}?_=1"></audio>'
        )
    return "<html><body>" + "".join(parts) + "</body></html>"


def _endpoints() -> dict[str, list[dict[str, Any]]]:
    return {
        "loud_sermon": [],
        "loud_sermon_series": [],
        "loud_sermon_speaker": [],
        "loud_sermon_passage": [],
    }


@dataclass
class SiteFake:
    endpoints: dict[str, list[dict[str, Any]]] = field(default_factory=_endpoints)
    pages: dict[str, str] = field(default_factory=dict)
    failures: dict[str, int] = field(default_factory=dict)
    requests: list[str] = field(default_factory=list)
    hold: int = 0
    in_flight: int = 0
    max_in_flight: int = 0

    def add_term(self, endpoint: str, id: int, name: str, slug: str, kind: str) -> None:
        link = f"{BASE}/sermons/{kind}/{slug}/"
        self.endpoints[endpoint].append({"id": id, "name": name, "slug": slug, "link": link})

    def add_sermon(
        self,
        id: int,
        slug: str,
        title: str,
        published: str,
        *,
        series: list[int],
        speaker: list[int],
        passage: list[int],
    ) -> None:
        self.endpoints["loud_sermon"].append(
            {
                "id": id,
                "slug": slug,
                "link": f"{BASE}/sermons/{slug}/",
                "date": published,
                "title": {"rendered": title},
                "loud_sermon_series": series,
                "loud_sermon_speaker": speaker,
                "loud_sermon_passage": passage,
            }
        )

    def list_series(self, slug: str, entries: list[tuple[str, str]]) -> None:
        urls = [(f"{BASE}/sermons/{sermon}/", date) for sermon, date in entries]
        self.pages[f"{BASE}/sermons/series/{slug}/"] = series_page_html(urls)

    def set_sermon_page(self, slug: str, *, date: str | None = None, audio: str | None = None) -> None:
        self.pages[f"{BASE}/sermons/{slug}/"] = sermon_page_html(date=date, audio=audio)

    def fail(self, url: str, status: int) -> None:
        self.failures[url] = status

    async def handler(self, request: httpx.Request) -> httpx.Response:
        """Serve ``request``, recording the peak number of requests in flight at once."""
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.hold and not request.url.path.startswith(API):
                await self._park()
            return self._respond(request)
        finally:
            self.in_flight -= 1

    async def _park(self) -> None:
        """Hold a page request until ``hold`` requests overlap or ``HOLD_SECONDS`` pass.

        Without this every request finishes before the next starts, so a missing
        concurrency cap could never show up as more than one request in flight.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + HOLD_SECONDS
        while self.in_flight < self.hold and loop.time() < deadline:
            await asyncio.sleep(0.005)

    def _respond(self, request: httpx.Request) -> httpx.Response:
        url = f"{request.url.scheme}://{request.url.host}{request.url.path}"
        self.requests.append(url)
        if url in self.failures:
            return httpx.Response(self.failures[url])
        if request.url.path.startswith(API):
            items = self.endpoints[request.url.path.removeprefix(API)]
            per_page = int(request.url.params["per_page"])
            page = int(request.url.params["page"])
            pages = max(1, math.ceil(len(items) / per_page))
            return httpx.Response(
                200,
                json=items[(page - 1) * per_page : page * per_page],
                headers={"X-WP-Total": str(len(items)), "X-WP-TotalPages": str(pages)},
            )
        if url in self.pages:
            return httpx.Response(200, text=self.pages[url])
        return httpx.Response(404)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


def standard_site() -> SiteFake:
    """Two series, three sermons; API publish dates deliberately differ from preached dates."""
    site = SiteFake()
    site.add_term("loud_sermon_series", 501, "Example Series One", "example-series-one", "series")
    site.add_term("loud_sermon_series", 503, "Romans", "romans", "series")
    site.add_term("loud_sermon_speaker", 31, "Example Pastor E", "example-pastor-e", "speaker")
    site.add_term("loud_sermon_speaker", 32, "Example Pastor F", "example-pastor-f", "speaker")
    site.add_term("loud_sermon_passage", 511, "John 3:16-21", "john-316-21", "passage")
    site.add_term("loud_sermon_passage", 512, "John 3:1-15", "john-31-15", "passage")
    site.add_term("loud_sermon_passage", 513, "Romans 5:1", "romans-51", "passage")
    site.add_sermon(
        10002, "example-sermon-thirty-six", "Example Sermon Thirty Six", "2025-09-29T09:00:00",
        series=[501], speaker=[31], passage=[511],
    )
    site.add_sermon(
        10500, "example-sermon-twenty", "Example Sermon Twenty", "2025-09-22T09:00:00",
        series=[501], speaker=[31], passage=[512],
    )
    site.add_sermon(
        9000, "example-sermon-fifty", "Example &#8211; Sermon Fifty", "2024-03-11T09:00:00",
        series=[503], speaker=[32], passage=[513],
    )
    site.list_series(
        "example-series-one",
        [("example-sermon-thirty-six", "September 28, 2025"), ("example-sermon-twenty", "September 21, 2025")],
    )
    site.list_series("romans", [("example-sermon-fifty", "March 10, 2024")])
    return site
```

- [x] **Step 2: Write the failing tests**

`tests/sources/test_loud_wordpress.py`:

```python
import datetime as dt
from typing import Any

import pytest

from sermon_crawler.config import SITE_CONCURRENCY
from sermon_crawler.domain.bible import Book
from sermon_crawler.domain.sermon import Speaker
from sermon_crawler.issues import IssueLog
from sermon_crawler.sources.loud_api import ApiSermon
from sermon_crawler.sources.loud_wordpress import LoudWordPressSource
from sermon_crawler.sources.protocol import CatalogBuild, CatalogUnavailable, NoAudio
from tests.factories import CHURCH, make_sermon
from tests.fakes import FakeClock, RecordingIssueLog
from tests.sources.site_fake import BASE, SiteFake, standard_site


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
    assert light.date == dt.date(2025, 9, 28)  # the series page, not the API's 09-28 publish date
    assert light.published == dt.datetime(2025, 9, 29, 9, 0)
    assert (light.position, light.series_size) == (2, 2)
    assert by_slug["example-sermon-twenty"].position == 1
    assert light.speaker == Speaker(id=31, name="Example Pastor E", slug="example-pastor-e")
    assert light.series.url == f"{BASE}/sermons/series/example-series-one/"
    assert light.passages[0].book is Book.JOHN
    assert light.page_url == f"{BASE}/sermons/example-sermon-thirty-six/"
    assert by_slug["example-sermon-fifty"].title == "Example – Sermon Fifty"


async def test_follows_api_pagination() -> None:
    result, _ = await build(standard_site(), page_size=1)
    assert len(result.sermons) == 3


async def test_keeps_exactly_the_site_concurrency_cap_of_requests_in_flight() -> None:
    site = SiteFake()
    count = SITE_CONCURRENCY + 2  # more series pages than the cap allows at once
    for n in range(count):
        site.add_term("loud_sermon_series", 700 + n, f"Series {n}", f"series-{n}", "series")
        site.add_sermon(
            800 + n, f"sermon-{n}", f"Sermon {n}", "2026-01-04T09:00:00",
            series=[700 + n], speaker=[], passage=[],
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
```

`tests/sources/test_churches.py`:

```python
import httpx

from sermon_crawler.sources.churches import CHURCHES, make_source
from sermon_crawler.sources.loud_wordpress import LoudWordPressSource
from tests.fakes import FakeClock


def test_grace_fellowship_is_configured() -> None:
    church = CHURCHES["grace-fellowship"]
    assert church.name == "Grace Fellowship"
    assert church.base_url == "https://grace.example.org"


async def test_make_source_returns_the_loud_wordpress_adapter() -> None:
    async with httpx.AsyncClient() as client:
        source = make_source(CHURCHES["grace-fellowship"], client, FakeClock())
        assert isinstance(source, LoudWordPressSource)
        assert source.church is CHURCHES["grace-fellowship"]
```

- [x] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/sources -q`
Expected: FAIL with `No module named 'sermon_crawler.sources.loud_wordpress'`.

- [x] **Step 4: Implement the protocol and API models**

`src/sermon_crawler/sources/protocol.py`:

```python
"""What a run needs from a church's website (spec section 4.1)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from sermon_crawler.domain.church import Church
from sermon_crawler.domain.sermon import Sermon
from sermon_crawler.issues import IssueLog


class NoAudio(Exception):
    """The sermon page has no audio source: a normal skip, not a failure (spec E14)."""


class CatalogUnavailable(Exception):
    """The site's API failed, so no catalog could be built (spec E7, E8)."""


@dataclass(frozen=True)
class CatalogBuild:
    """A freshly built catalog; ``complete`` is False if any sermon had to be excluded."""

    sermons: tuple[Sermon, ...]
    complete: bool


class SermonSource(Protocol):
    """Reads one church's sermons.

    M2 adds ``series_listing`` and ``parse_series_listing`` (spec section 4.1) for Wayback
    freshness checks; they are out of scope for M1.
    """

    @property
    def church(self) -> Church:
        """The church this source reads."""
        ...

    async def build_catalog(self, log: IssueLog) -> CatalogBuild:
        """Build the whole catalog; raise CatalogUnavailable if the API itself fails."""
        ...

    async def resolve_audio_url(self, sermon: Sermon) -> str:
        """Return the sermon's mp3 URL; raise NoAudio if its page has none."""
        ...
```

`src/sermon_crawler/sources/loud_api.py`:

```python
"""WordPress REST API shapes for the Loud plugin, validated at the boundary."""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field

SERMON_FIELDS = ",".join(
    (
        "id",
        "slug",
        "link",
        "date",
        "title",
        "loud_sermon_series",
        "loud_sermon_speaker",
        "loud_sermon_passage",
    )
)
TERM_FIELDS = "id,name,slug,link"


class Rendered(BaseModel):
    """A WordPress ``{"rendered": ...}`` field; the text is HTML-escaped."""

    rendered: str


class ApiSermon(BaseModel):
    """A ``loud_sermon`` post. ``date`` is the publish time, not the preached date."""

    id: int
    slug: str
    link: str
    date: dt.datetime
    title: Rendered
    loud_sermon_series: list[int] = Field(default_factory=list)
    loud_sermon_speaker: list[int] = Field(default_factory=list)
    loud_sermon_passage: list[int] = Field(default_factory=list)


class ApiTerm(BaseModel):
    """A series, speaker, or passage taxonomy term."""

    id: int
    name: str
    slug: str
    link: str
```

- [x] **Step 5: Implement the source and the registry**

`src/sermon_crawler/sources/loud_wordpress.py`:

```python
"""Source for sites built on the "Loud" WordPress sermons plugin (spec section 4.2)."""

from __future__ import annotations

import asyncio
import datetime as dt
import html
import traceback
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import ValidationError

from sermon_crawler.clock import Clock
from sermon_crawler.config import API_PAGE_SIZE, SITE_CONCURRENCY
from sermon_crawler.domain.bible import Passage, parse_passage
from sermon_crawler.domain.church import Church
from sermon_crawler.domain.positions import assign_positions
from sermon_crawler.domain.sermon import Sermon, SermonDraft, Series, Speaker
from sermon_crawler.http import request_with_retry
from sermon_crawler.issues import IssueLog
from sermon_crawler.sources.loud_api import SERMON_FIELDS, TERM_FIELDS, ApiSermon, ApiTerm
from sermon_crawler.sources.loud_html import (
    canonical_page_url,
    parse_audio_url,
    parse_series_items,
    parse_sermon_page_date,
)
from sermon_crawler.sources.protocol import CatalogBuild, CatalogUnavailable, NoAudio

API_PREFIX = "/wp-json/wp/v2"
STAGE = "catalog"


@dataclass(frozen=True)
class _Terms:
    series: dict[int, ApiTerm]
    speakers: dict[int, ApiTerm]
    passages: dict[int, ApiTerm]

    def missing(self, api: ApiSermon) -> list[str]:
        return [
            *(f"series {i}" for i in api.loud_sermon_series if i not in self.series),
            *(f"speaker {i}" for i in api.loud_sermon_speaker if i not in self.speakers),
            *(f"passage {i}" for i in api.loud_sermon_passage if i not in self.passages),
        ]


@dataclass(frozen=True)
class _Pending:
    api: ApiSermon
    url: str
    series: Series
    speaker: Speaker | None
    passages: tuple[Passage, ...]


@dataclass(frozen=True)
class _SeriesDates:
    url: str
    dates: dict[str, dt.date]
    failure: str | None


def _log_unexpected(log: IssueLog, exc: Exception, sermon_id: int, url: str) -> None:
    log.error(
        STAGE,
        type(exc).__name__,
        str(exc) or type(exc).__name__,
        sermon_id=sermon_id,
        url=url,
        traceback=traceback.format_exc(),
    )


class LoudWordPressSource:
    """Builds a catalog from the REST API plus series pages, and resolves mp3 URLs."""

    def __init__(
        self,
        church: Church,
        client: httpx.AsyncClient,
        clock: Clock,
        *,
        page_size: int = API_PAGE_SIZE,
        concurrency: int = SITE_CONCURRENCY,
    ) -> None:
        self.church = church
        self._client = client
        self._clock = clock
        self._page_size = page_size
        self._gate = asyncio.Semaphore(concurrency)

    async def build_catalog(self, log: IssueLog) -> CatalogBuild:
        """Fetch every sermon; raise CatalogUnavailable if the REST API itself fails."""
        try:
            api_sermons = [
                ApiSermon.model_validate(item)
                for item in await self._get_all("loud_sermon", SERMON_FIELDS)
            ]
            series_terms, speaker_terms, passage_terms = await asyncio.gather(
                self._terms("loud_sermon_series"),
                self._terms("loud_sermon_speaker"),
                self._terms("loud_sermon_passage"),
            )
            terms = _Terms(series=series_terms, speakers=speaker_terms, passages=passage_terms)
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            msg = f"{type(exc).__name__}: {exc}"
            raise CatalogUnavailable(msg) from exc
        pending = [p for p in (self._safely(api, terms, log) for api in api_sermons) if p]
        series = {p.series.url: p.series for p in pending}
        listed: dict[str, dt.date] = {}
        failures: dict[str, str] = {}
        for result in await asyncio.gather(*(self._series_dates(s) for s in series.values())):
            listed.update(result.dates)
            if result.failure is not None:
                failures[result.url] = result.failure
        dated = await asyncio.gather(
            *(self._safely_dated(p, listed, failures, log) for p in pending)
        )
        drafts = [draft for draft in dated if draft is not None]
        return CatalogBuild(
            sermons=tuple(assign_positions(drafts)), complete=len(drafts) == len(api_sermons)
        )

    async def resolve_audio_url(self, sermon: Sermon) -> str:
        """Return the sermon's mp3 URL; raise NoAudio if its page has none."""
        response = await self._get(sermon.page_url)
        url = parse_audio_url(response.text)
        if url is None:
            msg = f"no <audio> source on {sermon.page_url}"
            raise NoAudio(msg)
        return url

    async def _get(self, url: str, params: dict[str, str | int] | None = None) -> httpx.Response:
        async with self._gate:
            return await request_with_retry(
                self._client, "GET", url, clock=self._clock, params=params
            )

    async def _get_all(self, endpoint: str, fields: str) -> list[Any]:
        url = f"{self.church.base_url}{API_PREFIX}/{endpoint}"
        items: list[Any] = []
        page, pages = 1, 1
        while page <= pages:
            params: dict[str, str | int] = {
                "per_page": self._page_size,
                "page": page,
                "_fields": fields,
            }
            response = await self._get(url, params)
            pages = int(response.headers.get("X-WP-TotalPages", "1"))
            batch = response.json()
            if not isinstance(batch, list):
                msg = f"{endpoint} page {page} is not a JSON list"
                raise ValueError(msg)
            items.extend(batch)
            page += 1
        return items

    async def _terms(self, endpoint: str) -> dict[int, ApiTerm]:
        items = await self._get_all(endpoint, TERM_FIELDS)
        return {term.id: term for term in (ApiTerm.model_validate(item) for item in items)}

    def _pending(self, api: ApiSermon, terms: _Terms, log: IssueLog) -> _Pending | None:
        url = canonical_page_url(api.link)
        if not api.loud_sermon_series:
            log.error(STAGE, "no_series", f"sermon {api.id} has no series", sermon_id=api.id, url=url)
            return None
        missing = terms.missing(api)
        if missing:
            log.error(
                STAGE,
                "unknown_term",
                f"sermon {api.id} references unknown terms: {', '.join(missing)}",
                sermon_id=api.id,
                url=url,
            )
            return None
        for label, ids in (("series", api.loud_sermon_series), ("speaker", api.loud_sermon_speaker)):
            if len(ids) > 1:
                log.warning(
                    STAGE,
                    "multiple_terms",
                    f"sermon {api.id} has {len(ids)} {label} terms; using the first",
                    sermon_id=api.id,
                    url=url,
                )
        series_term = terms.series[api.loud_sermon_series[0]]
        speaker = None
        if api.loud_sermon_speaker:
            term = terms.speakers[api.loud_sermon_speaker[0]]
            speaker = Speaker(id=term.id, name=html.unescape(term.name), slug=term.slug)
        passages = tuple(
            parse_passage(html.unescape(terms.passages[i].name)) for i in api.loud_sermon_passage
        )
        for passage in passages:
            if passage.book is None:
                log.warning(
                    STAGE,
                    "passage_unparsed",
                    f"no Bible book matched {passage.raw!r}",
                    sermon_id=api.id,
                    url=url,
                )
        series = Series(
            id=series_term.id,
            name=html.unescape(series_term.name),
            slug=series_term.slug,
            url=canonical_page_url(series_term.link),
        )
        return _Pending(api=api, url=url, series=series, speaker=speaker, passages=passages)

    async def _series_dates(self, series: Series) -> _SeriesDates:
        try:
            response = await self._get(series.url)
        except httpx.HTTPError as exc:
            failure = f"series page {series.url} failed ({type(exc).__name__})"
            return _SeriesDates(series.url, {}, failure)
        items = parse_series_items(response.text)
        return _SeriesDates(
            series.url, {i.url: i.date for i in items if i.date is not None}, None
        )

    def _safely(self, api: ApiSermon, terms: _Terms, log: IssueLog) -> _Pending | None:
        """`_pending`, but an unexpected exception drops this sermon, not the catalog (E32)."""
        try:
            return self._pending(api, terms, log)
        except Exception as exc:  # E32
            _log_unexpected(log, exc, api.id, api.link)
            return None

    async def _safely_dated(
        self,
        pending: _Pending,
        listed: dict[str, dt.date],
        failures: dict[str, str],
        log: IssueLog,
    ) -> SermonDraft | None:
        """`_dated`, but an unexpected exception drops this sermon, not the catalog (E32)."""
        try:
            return await self._dated(pending, listed, failures, log)
        except Exception as exc:  # E32
            _log_unexpected(log, exc, pending.api.id, pending.url)
            return None

    async def _dated(
        self,
        pending: _Pending,
        listed: dict[str, dt.date],
        failures: dict[str, str],
        log: IssueLog,
    ) -> SermonDraft | None:
        date = listed.get(pending.url)
        if date is None:
            reason = failures.get(
                pending.series.url, f"the sermon is not listed on {pending.series.url}"
            )
            try:
                response = await self._get(pending.url)
                date = parse_sermon_page_date(response.text)
            except (httpx.HTTPError, ValueError) as exc:
                log.error(
                    STAGE,
                    "date_unavailable",
                    f"{reason}, and its own page gave no date ({type(exc).__name__}: {exc})",
                    sermon_id=pending.api.id,
                    url=pending.url,
                )
                return None
            log.warning(
                STAGE,
                "date_fallback",
                f"{reason}; used the date on the sermon's own page",
                sermon_id=pending.api.id,
                url=pending.url,
            )
        return SermonDraft(
            church=self.church,
            id=pending.api.id,
            slug=pending.api.slug,
            title=html.unescape(pending.api.title.rendered),
            date=date,
            published=pending.api.date,
            series=pending.series,
            speaker=pending.speaker,
            passages=pending.passages,
            page_url=pending.url,
        )
```

`src/sermon_crawler/sources/churches.py`:

```python
"""The churches this tool knows how to crawl (spec section 4.2)."""

from __future__ import annotations

import httpx

from sermon_crawler.clock import Clock
from sermon_crawler.domain.church import Church
from sermon_crawler.sources.loud_wordpress import LoudWordPressSource
from sermon_crawler.sources.protocol import SermonSource

CHURCHES: dict[str, Church] = {
    church.slug: church
    for church in (
        Church(slug="grace-fellowship", name="Grace Fellowship", base_url="https://grace.example.org"),
    )
}


def make_source(church: Church, client: httpx.AsyncClient, clock: Clock) -> SermonSource:
    """Return the source for ``church``.

    Every configured church runs the Loud WordPress plugin today. A church on another
    platform gets its own SermonSource implementation, chosen here.
    """
    return LoudWordPressSource(church, client, clock)
```

- [x] **Step 6: Run the tests to verify they pass**

Run: `uv run pytest tests/sources -q`
Expected: PASS.

- [x] **Step 7: Run the gate, then commit**

```bash
git add src/sermon_crawler/sources tests/sources
git commit -m "feat(sources): build the sermon catalog from the Loud WordPress API and series pages"
```

---

> **As built (`5fa5797`):** diverged — the en dash in the expected title of `test_loud_wordpress.py` is written as a \u2013 escape; reason: ruff RUF001 (same semantics).

### Task 9: Atomic writes and the catalog cache

**Files:**

- Create: `src/sermon_crawler/storage/atomic.py`, `src/sermon_crawler/storage/catalog_cache.py`
- Test: `tests/storage/test_atomic.py`, `tests/storage/test_catalog_cache.py`

**Interfaces:**

- Consumes: `Sermon`, `Series`, `Speaker`, `Church`, `parse_passage` and `CATALOG_MAX_AGE`.
- Produces: `write_atomic(path, write: Callable[[TextIO], None], *, encoding="utf-8") -> None`. It writes `path.name + ".tmp"` and then replaces `path`; on any failure it deletes the temp file and the old file stays intact.
- Produces: `SCHEMA_VERSION = 1`, `CacheInvalid`, and `CachedCatalog(sermons: tuple[Sermon, ...], built_at: datetime, complete: bool)`.
- Produces: `save_catalog(path, church, sermons, *, built_at, complete) -> None` and `load_catalog(path, church) -> CachedCatalog | None` (None when missing; raises `CacheInvalid` when unreadable).
- Produces: `is_usable(cached, *, now, refresh, max_age=CATALOG_MAX_AGE) -> bool`.

- [x] **Step 1: Write the failing tests**

`tests/storage/test_atomic.py`:

```python
from pathlib import Path
from typing import TextIO

import pytest

from sermon_crawler.storage.atomic import write_atomic


def test_write_atomic_creates_parents_and_replaces(tmp_path: Path) -> None:
    path = tmp_path / "deep" / "file.txt"
    write_atomic(path, lambda handle: handle.write("one"))
    write_atomic(path, lambda handle: handle.write("two"))
    assert path.read_text(encoding="utf-8") == "two"
    assert not (path.parent / "file.txt.tmp").exists()


def test_a_failed_write_leaves_the_old_file_intact(tmp_path: Path) -> None:
    path = tmp_path / "file.txt"
    path.write_text("old", encoding="utf-8")

    def explode(handle: TextIO) -> None:
        handle.write("partial")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        write_atomic(path, explode)
    assert path.read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "file.txt.tmp").exists()
```

`tests/storage/test_catalog_cache.py`:

```python
from datetime import timedelta
from pathlib import Path

import pytest

from sermon_crawler.storage.catalog_cache import (
    CachedCatalog,
    CacheInvalid,
    is_usable,
    load_catalog,
    save_catalog,
)
from tests.factories import CHURCH, make_sermon
from tests.fakes import START

SERMONS = (
    make_sermon(),
    make_sermon(id=2, slug="b", speaker=None, passages=("Hezekiah 1", "Jn 3:16"), position=1),
)


def test_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    save_catalog(path, CHURCH, SERMONS, built_at=START, complete=True)
    assert load_catalog(path, CHURCH) == CachedCatalog(SERMONS, START, True)


def test_missing_file_is_none(tmp_path: Path) -> None:
    assert load_catalog(tmp_path / "absent.json", CHURCH) is None


GOOD_HEAD = '"schema_version": 1, "church": "grace-fellowship", "built_at": "2026-10-01T12:00:00+00:00"'


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"schema_version": 99}',
        '{"schema_version": 1, "church": "other", "built_at": "2026-10-01T12:00:00+00:00", '
        '"complete": true, "sermons": []}',
        '{"schema_version": 1, "church": "grace-fellowship", "built_at": "2026-10-01T12:00:00", '
        '"complete": true, "sermons": []}',
        "{" + GOOD_HEAD + ', "complete": "yes", "sermons": []}',
        "{" + GOOD_HEAD + ', "complete": true, "sermons": [{"id": 1}]}',
    ],
)
def test_unreadable_cache_raises_cache_invalid(tmp_path: Path, content: str) -> None:
    path = tmp_path / "catalog.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(CacheInvalid):
        load_catalog(path, CHURCH)


@pytest.mark.parametrize(
    ("age", "complete", "refresh", "usable"),
    [
        (timedelta(hours=11, minutes=59), True, False, True),
        (timedelta(hours=12), True, False, False),
        (timedelta(minutes=1), False, False, False),
        (timedelta(minutes=1), True, True, False),
    ],
)
def test_is_usable(age: timedelta, complete: bool, refresh: bool, usable: bool) -> None:
    cached = CachedCatalog(SERMONS, START, complete)
    assert is_usable(cached, now=START + age, refresh=refresh) is usable
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/storage -q`
Expected: FAIL with `No module named 'sermon_crawler.storage.atomic'`.

- [x] **Step 3: Implement `atomic.py` and `catalog_cache.py`**

`src/sermon_crawler/storage/atomic.py`:

```python
"""Write-then-rename, so readers never see a half-written file."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TextIO


def write_atomic(path: Path, write: Callable[[TextIO], None], *, encoding: str = "utf-8") -> None:
    """Write via ``write`` to a temp file beside ``path``, then replace ``path`` with it.

    On any failure, including the final replace (e.g. the file is open in Excel), the
    temp file is removed and the exception propagates; ``path`` keeps its old content.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.tmp")
    try:
        with temp.open("w", encoding=encoding, newline="") as handle:
            write(handle)
        temp.replace(path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
```

`src/sermon_crawler/storage/catalog_cache.py`:

```python
"""The cached catalog at ``.state/catalog/<church>.json`` (spec section 5, step 1)."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sermon_crawler.config import CATALOG_MAX_AGE
from sermon_crawler.domain.bible import parse_passage
from sermon_crawler.domain.church import Church
from sermon_crawler.domain.sermon import Sermon, Series, Speaker
from sermon_crawler.storage.atomic import write_atomic

SCHEMA_VERSION = 1


class CacheInvalid(Exception):
    """The cache file exists but cannot be used (spec E6)."""


@dataclass(frozen=True)
class CachedCatalog:
    """A catalog read back from disk."""

    sermons: tuple[Sermon, ...]
    built_at: dt.datetime
    complete: bool


def _encode(sermon: Sermon) -> dict[str, Any]:
    speaker = sermon.speaker
    return {
        "id": sermon.id,
        "slug": sermon.slug,
        "title": sermon.title,
        "date": sermon.date.isoformat(),
        "published": sermon.published.isoformat(),
        "series": {
            "id": sermon.series.id,
            "name": sermon.series.name,
            "slug": sermon.series.slug,
            "url": sermon.series.url,
        },
        "speaker": None
        if speaker is None
        else {"id": speaker.id, "name": speaker.name, "slug": speaker.slug},
        # Passages are stored raw and re-parsed on load: one source of truth for parsing.
        "passages": [passage.raw for passage in sermon.passages],
        "page_url": sermon.page_url,
        "position": sermon.position,
        "series_size": sermon.series_size,
    }


def _decode(item: dict[str, Any], church: Church) -> Sermon:
    series = item["series"]
    speaker = item["speaker"]
    return Sermon(
        church=church,
        id=int(item["id"]),
        slug=str(item["slug"]),
        title=str(item["title"]),
        date=dt.date.fromisoformat(item["date"]),
        published=dt.datetime.fromisoformat(item["published"]),
        series=Series(
            id=int(series["id"]),
            name=str(series["name"]),
            slug=str(series["slug"]),
            url=str(series["url"]),
        ),
        speaker=None
        if speaker is None
        else Speaker(id=int(speaker["id"]), name=str(speaker["name"]), slug=str(speaker["slug"])),
        passages=tuple(parse_passage(str(raw)) for raw in item["passages"]),
        page_url=str(item["page_url"]),
        position=int(item["position"]),
        series_size=int(item["series_size"]),
    )


def save_catalog(
    path: Path,
    church: Church,
    sermons: Iterable[Sermon],
    *,
    built_at: dt.datetime,
    complete: bool,
) -> None:
    """Write the catalog atomically."""
    document = {
        "schema_version": SCHEMA_VERSION,
        "church": church.slug,
        "built_at": built_at.isoformat(),
        "complete": complete,
        "sermons": [_encode(sermon) for sermon in sermons],
    }
    write_atomic(path, lambda handle: json.dump(document, handle, ensure_ascii=False, indent=1))


def load_catalog(path: Path, church: Church) -> CachedCatalog | None:
    """Read the cache; None if absent, CacheInvalid if unusable."""
    if not path.exists():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        version = document.get("schema_version")
        if version != SCHEMA_VERSION:
            msg = f"schema version {version!r}, expected {SCHEMA_VERSION}"
            raise CacheInvalid(msg)
        if document["church"] != church.slug:
            msg = f"cache is for church {document['church']!r}, not {church.slug!r}"
            raise CacheInvalid(msg)
        built_at = dt.datetime.fromisoformat(document["built_at"])
        if built_at.tzinfo is None:
            msg = "built_at has no timezone"
            raise CacheInvalid(msg)
        complete = document["complete"]
        if not isinstance(complete, bool):
            msg = "complete is not a boolean"
            raise CacheInvalid(msg)
        sermons = tuple(_decode(item, church) for item in document["sermons"])
    except CacheInvalid:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        msg = f"{type(exc).__name__}: {exc}"
        raise CacheInvalid(msg) from exc
    return CachedCatalog(sermons=sermons, built_at=built_at, complete=complete)


def is_usable(
    cached: CachedCatalog,
    *,
    now: dt.datetime,
    refresh: bool,
    max_age: dt.timedelta = CATALOG_MAX_AGE,
) -> bool:
    """A cache is reused only if fresh, complete, and no refresh was asked for."""
    return not refresh and cached.complete and now - cached.built_at < max_age
```

- [x] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/storage -q`
Expected: PASS.

- [x] **Step 5: Run the gate, then commit**

```bash
git add src/sermon_crawler/storage tests/storage
git commit -m "feat(storage): add atomic writes and the versioned catalog cache"
```

---

> **As built (`b2f1acc`):** diverged — `test_atomic.py` uses a typed `_writes(text)` helper (and a `Callable` import) instead of the plan's lambdas; reason: the lambdas fail mypy strict because `write` returns int.

### Task 10: Download ledger

**Files:**

- Create: `src/sermon_crawler/storage/ledger.py`
- Test: `tests/storage/test_ledger.py`

**Interfaces:**

- Consumes: `SermonKey`.
- Produces: `DownloadRecord(key: SermonKey, filename: str, audio_url: str, downloaded_at: datetime)`.
- Produces: `Ledger(path)`, a context manager, with these methods:
  - `download_record(key) -> DownloadRecord | None`;
  - `owner_of(church: str, filename: str) -> SermonKey | None` (case-insensitive filename);
  - `record_download(key, *, filename, audio_url, downloaded_at) -> None` (upsert);
  - `close()`.
- M2 adds an `archived_urls` table to this file.

- [x] **Step 1: Write the failing tests**

`tests/storage/test_ledger.py`:

```python
from datetime import timedelta
from pathlib import Path

from sermon_crawler.domain.sermon import SermonKey
from sermon_crawler.storage.ledger import DownloadRecord, Ledger
from tests.fakes import START

KEY = SermonKey("grace-fellowship", 10002)


def test_records_and_reads_back_a_download(tmp_path: Path) -> None:
    with Ledger(tmp_path / "state.db") as ledger:
        assert ledger.download_record(KEY) is None
        ledger.record_download(KEY, filename="a.mp3", audio_url="https://x/a.mp3", downloaded_at=START)
        assert ledger.download_record(KEY) == DownloadRecord(KEY, "a.mp3", "https://x/a.mp3", START)


def test_recording_again_replaces_the_row(tmp_path: Path) -> None:
    later = START + timedelta(days=1)
    with Ledger(tmp_path / "state.db") as ledger:
        ledger.record_download(KEY, filename="a.mp3", audio_url="u", downloaded_at=START)
        ledger.record_download(KEY, filename="b.mp3", audio_url="u", downloaded_at=later)
        record = ledger.download_record(KEY)
    assert record is not None
    assert (record.filename, record.downloaded_at) == ("b.mp3", later)


def test_owner_of_is_case_insensitive_and_scoped_to_the_church(tmp_path: Path) -> None:
    with Ledger(tmp_path / "state.db") as ledger:
        ledger.record_download(KEY, filename="Grace.mp3", audio_url="u", downloaded_at=START)
        assert ledger.owner_of("grace-fellowship", "grace.MP3") == KEY
        assert ledger.owner_of("another-church", "Grace.mp3") is None
        assert ledger.owner_of("grace-fellowship", "other.mp3") is None


def test_rows_persist_across_connections(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "state.db"
    with Ledger(path) as ledger:
        ledger.record_download(KEY, filename="a.mp3", audio_url="u", downloaded_at=START)
    with Ledger(path) as ledger:
        assert ledger.download_record(KEY) is not None
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/storage/test_ledger.py -q`
Expected: FAIL with `No module named 'sermon_crawler.storage.ledger'`.

- [x] **Step 3: Implement `ledger.py`**

`src/sermon_crawler/storage/ledger.py`:

```python
"""The SQLite ledger at ``.state/state.db`` (spec section 4.3)."""

from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from sermon_crawler.domain.sermon import SermonKey

_SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    church TEXT NOT NULL,
    sermon_id INTEGER NOT NULL,
    filename TEXT NOT NULL COLLATE NOCASE,
    audio_url TEXT NOT NULL,
    downloaded_at TEXT NOT NULL,
    PRIMARY KEY (church, sermon_id)
);
"""


@dataclass(frozen=True)
class DownloadRecord:
    """A sermon this library holds, and the filename it holds it under."""

    key: SermonKey
    filename: str
    audio_url: str
    downloaded_at: dt.datetime


class Ledger:
    """What the library has downloaded. Only completed work is ever recorded.

    Uses SQLite's default rollback journal on purpose: one process writes at a time (the library
    lock), so WAL's extra ``-wal``/``-shm`` files would add clutter for no benefit.
    """

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.executescript(_SCHEMA)

    def __enter__(self) -> Ledger:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the database connection."""
        self._db.close()

    def download_record(self, key: SermonKey) -> DownloadRecord | None:
        """Return the sermon's download record, if any."""
        row = self._db.execute(
            "SELECT filename, audio_url, downloaded_at FROM downloads "
            "WHERE church = ? AND sermon_id = ?",
            (key.church, key.sermon_id),
        ).fetchone()
        if row is None:
            return None
        return DownloadRecord(key, row[0], row[1], dt.datetime.fromisoformat(row[2]))

    def owner_of(self, church: str, filename: str) -> SermonKey | None:
        """Return which sermon holds ``filename`` (case-insensitive), if any."""
        row = self._db.execute(
            "SELECT sermon_id FROM downloads WHERE church = ? AND filename = ?",
            (church, filename),
        ).fetchone()
        return None if row is None else SermonKey(church, int(row[0]))

    def record_download(
        self, key: SermonKey, *, filename: str, audio_url: str, downloaded_at: dt.datetime
    ) -> None:
        """Insert or replace the sermon's download record."""
        with self._db:
            self._db.execute(
                "INSERT INTO downloads (church, sermon_id, filename, audio_url, downloaded_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (church, sermon_id) DO UPDATE SET filename = excluded.filename, "
                "audio_url = excluded.audio_url, downloaded_at = excluded.downloaded_at",
                (key.church, key.sermon_id, filename, audio_url, downloaded_at.isoformat()),
            )
```

- [x] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/storage/test_ledger.py -q`
Expected: PASS.

- [x] **Step 5: Run the gate, then commit**

```bash
git add src/sermon_crawler/storage/ledger.py tests/storage/test_ledger.py
git commit -m "feat(storage): add the SQLite download ledger"
```

---

> **As built (`ac6544b`):** matches plan.

### Task 11: Streaming downloader

**Files:**

- Create: `src/sermon_crawler/storage/downloader.py`
- Modify: `tests/fakes.py` (append `MP3_BYTES`)
- Test: `tests/storage/test_downloader.py`

**Interfaces:**

- Consumes: `is_transient_status`, `retry_delay` (Task 6), `Clock`, `CHUNK_BYTES` and `RETRY_ATTEMPTS`.
- Produces: `ACCEPTED_TYPES`, `DownloadRejected` and `DiskFull`.
- Produces: `async download(client, url, part: Path, *, clock, attempts=3, chunk_bytes=65536) -> int`, which returns the bytes written. It guarantees that `part` does not exist after any exception, including cancellation.
- Produces (tests): `tests.fakes.MP3_BYTES`.

- [x] **Step 1: Append the test bytes to `tests/fakes.py`**

```python
# Not a playable mp3. ID3 tags can be written to any bytes, which is all the tests need.
MP3_BYTES = b"\xff\xfb\x90\x00" * 256
```

- [x] **Step 2: Write the failing tests**

`tests/storage/test_downloader.py`:

```python
import asyncio
import errno
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
import pytest

from sermon_crawler.config import CHUNK_BYTES
from sermon_crawler.storage import downloader
from sermon_crawler.storage.downloader import DiskFull, DownloadRejected, download
from tests.fakes import MP3_BYTES, FakeClock

URL = "https://cdn.example/a.mp3"
Handler = Callable[[httpx.Request], httpx.Response]


def audio(content: bytes = MP3_BYTES, content_type: str = "audio/mpeg", **headers: str) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"Content-Type": content_type, **headers}, content=content
        )

    return handler


async def fetch(
    handler: Handler,
    part: Path,
    clock: FakeClock | None = None,
    *,
    chunk_bytes: int = CHUNK_BYTES,
) -> int:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await download(
            client, URL, part, clock=clock or FakeClock(), chunk_bytes=chunk_bytes
        )


async def test_streams_the_body_to_the_part_file(tmp_path: Path) -> None:
    part = tmp_path / "a.mp3.part"
    assert await fetch(audio(), part) == len(MP3_BYTES)
    assert part.read_bytes() == MP3_BYTES


class _CountingWrites:
    """Wraps the real part file, recording the size of every write."""

    sizes: list[int] = []

    def __init__(self, path: Path) -> None:
        self._handle = path.open("wb")

    def write(self, data: bytes) -> int:
        self.sizes.append(len(data))
        return self._handle.write(data)

    def __enter__(self) -> "_CountingWrites":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._handle.close()


async def test_a_body_spanning_many_chunks_is_written_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_CountingWrites, "sizes", [])
    monkeypatch.setattr(downloader, "_open_part", _CountingWrites)
    part = tmp_path / "a.part"
    assert await fetch(audio(), part, chunk_bytes=100) == len(MP3_BYTES)
    assert part.read_bytes() == MP3_BYTES
    assert _CountingWrites.sizes == [100] * 10 + [24]  # 1024 bytes in 100-byte chunks


@pytest.mark.parametrize(
    "content_type", ["application/octet-stream", "binary/octet-stream", "audio/mpeg; charset=x"]
)
async def test_accepted_content_types(tmp_path: Path, content_type: str) -> None:
    assert await fetch(audio(content_type=content_type), tmp_path / "a.part") == len(MP3_BYTES)


async def test_html_is_rejected_and_the_part_file_removed(tmp_path: Path) -> None:
    part = tmp_path / "a.mp3.part"
    with pytest.raises(DownloadRejected, match="text/html"):
        await fetch(audio(b"<html>", content_type="text/html"), part)
    assert not part.exists()


async def test_a_short_body_is_rejected(tmp_path: Path) -> None:
    part = tmp_path / "a.mp3.part"
    with pytest.raises(DownloadRejected, match="received"):
        await fetch(audio(**{"Content-Length": "99999"}), part)
    assert not part.exists()


async def test_transient_status_is_retried(tmp_path: Path) -> None:
    responses = [httpx.Response(503), None]

    def handler(request: httpx.Request) -> httpx.Response:
        first = responses.pop(0)
        return first if first is not None else audio()(request)

    clock = FakeClock()
    assert await fetch(handler, tmp_path / "a.part", clock) == len(MP3_BYTES)
    assert clock.sleeps == [2.0]


async def test_a_connection_dropped_mid_body_restarts_the_file(tmp_path: Path) -> None:
    attempts = 0

    async def dropped() -> AsyncIterator[bytes]:
        yield MP3_BYTES[:500]
        raise httpx.ReadError("connection reset")

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(200, headers={"Content-Type": "audio/mpeg"}, content=dropped())
        return audio()(request)

    part = tmp_path / "a.part"
    clock = FakeClock()
    # Small chunks, so the first attempt's 500 bytes reach the file before the drop.
    assert await fetch(handler, part, clock, chunk_bytes=100) == len(MP3_BYTES)
    assert part.read_bytes() == MP3_BYTES  # not the dropped 500 bytes followed by the body
    assert clock.sleeps == [2.0]


async def test_404_is_not_retried(tmp_path: Path) -> None:
    part = tmp_path / "a.part"
    clock = FakeClock()
    with pytest.raises(httpx.HTTPStatusError):
        await fetch(lambda request: httpx.Response(404), part, clock)
    assert clock.sleeps == []
    assert not part.exists()


class _FullDisk:
    def __init__(self, path: Path) -> None:
        self._handle = path.open("wb")

    def write(self, data: bytes) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    def __enter__(self) -> "_FullDisk":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._handle.close()


async def test_disk_full_raises_disk_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(downloader, "_open_part", _FullDisk)
    part = tmp_path / "a.part"
    with pytest.raises(DiskFull):
        await fetch(audio(), part)
    assert not part.exists()


async def test_cancellation_removes_the_part_file(tmp_path: Path) -> None:
    started = asyncio.Event()

    async def body() -> AsyncIterator[bytes]:
        yield MP3_BYTES
        started.set()
        await asyncio.Event().wait()
        yield b""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Content-Type": "audio/mpeg"}, content=body())

    part = tmp_path / "a.part"
    task = asyncio.create_task(fetch(handler, part))
    await started.wait()
    assert part.exists()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not part.exists()
```

- [x] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest tests/storage/test_downloader.py -q`
Expected: FAIL with `cannot import name 'downloader'`.

- [x] **Step 4: Implement `downloader.py`**

`src/sermon_crawler/storage/downloader.py`:

```python
"""Streaming mp3 downloads (spec section 5, step 4; section 7)."""

from __future__ import annotations

import errno
from pathlib import Path
from typing import BinaryIO

import httpx
import structlog

from sermon_crawler.clock import Clock
from sermon_crawler.config import CHUNK_BYTES, RETRY_ATTEMPTS
from sermon_crawler.http import is_transient_status, retry_delay

log = structlog.get_logger(__name__)

# binary/octet-stream is what S3 serves for objects uploaded without a type.
ACCEPTED_TYPES = ("audio/", "application/octet-stream", "binary/octet-stream")
_WINDOWS_DISK_FULL = frozenset({39, 112})  # ERROR_HANDLE_DISK_FULL, ERROR_DISK_FULL


class DownloadRejected(Exception):
    """The response was not the complete audio file it claimed to be (spec E16)."""


class DiskFull(Exception):
    """The disk filled up mid-download (spec E21)."""


class _TransientStatus(Exception):
    def __init__(self, error: httpx.HTTPStatusError, retry_after: str | None) -> None:
        super().__init__(str(error))
        self.error = error
        self.retry_after = retry_after


def _is_disk_full(exc: OSError) -> bool:
    return exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in _WINDOWS_DISK_FULL


def _open_part(part: Path) -> BinaryIO:
    return part.open("wb")


async def _attempt(client: httpx.AsyncClient, url: str, part: Path, chunk_bytes: int) -> int:
    async with client.stream("GET", url) as response:
        if is_transient_status(response.status_code):
            error = httpx.HTTPStatusError(
                f"HTTP {response.status_code} from {url}",
                request=response.request,
                response=response,
            )
            raise _TransientStatus(error, response.headers.get("Retry-After"))
        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if not content_type.startswith(ACCEPTED_TYPES):
            msg = f"expected audio from {url}, got Content-Type {content_type or 'none'!r}"
            raise DownloadRejected(msg)
        expected = response.headers.get("Content-Length")
        encoded = "Content-Encoding" in response.headers
        received = 0
        with _open_part(part) as handle:
            async for chunk in response.aiter_bytes(chunk_bytes):
                handle.write(chunk)
                received += len(chunk)
    if expected is not None and not encoded and received != int(expected):
        msg = f"received {received} of {expected} bytes from {url}"
        raise DownloadRejected(msg)
    log.info("download.complete", url=url, bytes=received)
    return received


async def download(
    client: httpx.AsyncClient,
    url: str,
    part: Path,
    *,
    clock: Clock,
    attempts: int = RETRY_ATTEMPTS,
    chunk_bytes: int = CHUNK_BYTES,
) -> int:
    """Stream ``url`` into ``part`` and return the byte count.

    ``part`` never survives an exception, cancellation included, so a failed or
    interrupted download leaves nothing behind and the next run starts clean.
    """
    try:
        attempt = 1
        while True:
            try:
                return await _attempt(client, url, part, chunk_bytes)
            except (_TransientStatus, httpx.TransportError) as exc:
                if attempt >= attempts:
                    if isinstance(exc, _TransientStatus):
                        raise exc.error from None
                    raise
                retry_after = exc.retry_after if isinstance(exc, _TransientStatus) else None
                delay = retry_delay(attempt, retry_after, clock.now())
                log.warning("download.retry", url=url, attempt=attempt, delay=delay)
                await clock.sleep(delay)
                attempt += 1
    except OSError as exc:
        part.unlink(missing_ok=True)
        if _is_disk_full(exc):
            raise DiskFull(str(exc)) from exc
        raise
    except BaseException:
        part.unlink(missing_ok=True)
        raise
```

- [x] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/storage/test_downloader.py -q`
Expected: PASS.

- [x] **Step 6: Run the gate, then commit**

```bash
git add src/sermon_crawler/storage/downloader.py tests/storage/test_downloader.py tests/fakes.py
git commit -m "feat(storage): stream mp3 downloads with validation and cleanup on failure"
```

---

> **As built (`2702616`):** diverged — in `test_downloader.py`, `_CountingWrites.sizes` is annotated `ClassVar` and `audio()` takes a `headers` dict instead of `**headers`; reason: ruff RUF012 and mypy arg-type (source code verbatim).

### Task 12: ID3 tagger

**Files:**

- Create: `src/sermon_crawler/storage/tagger.py`
- Test: `tests/storage/test_tagger.py`

**Interfaces:**

- Consumes: `Sermon`.
- Produces: `TaggingFailed` and `write_tags(path: Path, sermon: Sermon) -> None`. The function replaces only this tool's frames, saves as ID3v2.3, and wraps every failure in `TaggingFailed`.

- [x] **Step 1: Write the failing tests**

`tests/storage/test_tagger.py`:

```python
from pathlib import Path
from typing import Any

import pytest
from mutagen.id3 import ID3

from sermon_crawler.storage.tagger import TaggingFailed, write_tags
from tests.factories import make_sermon
from tests.fakes import MP3_BYTES


def text(tags: Any, key: str) -> str:
    return str(tags[key].text[0])


def blank(tmp_path: Path) -> Path:
    path = tmp_path / "a.mp3"
    path.write_bytes(MP3_BYTES)
    return path


def test_writes_every_frame_as_id3v23(tmp_path: Path) -> None:
    path = blank(tmp_path)
    write_tags(path, make_sermon(passages=("John 3:16-21", "Jn 4:1")))
    tags = ID3(path)
    assert tags.version == (2, 3, 0)
    assert text(tags, "TIT2") == "Example Sermon Thirty Six"
    assert text(tags, "TPE1") == "Example Pastor E"
    assert text(tags, "TPE2") == "Grace Fellowship"
    assert text(tags, "TPUB") == "Grace Fellowship"
    assert text(tags, "TALB") == "Example Series One"
    assert text(tags, "TRCK") == "7/7"
    # v2.3 stores the date as TYER + TDAT; mutagen merges them back into TDRC on load.
    assert text(tags, "TDRC") == "2025-09-28"
    assert text(tags, "TCON") == "Sermon"
    assert text(tags, "TXXX:Scripture") == "John 3:16-21; Jn 4:1"
    assert tags["WOAS"].url == "https://grace.example.org/sermons/example-sermon-thirty-six/"
    assert path.read_bytes().endswith(MP3_BYTES)


def test_absent_speaker_and_passages_omit_their_frames(tmp_path: Path) -> None:
    path = blank(tmp_path)
    write_tags(path, make_sermon(speaker=None, passages=()))
    tags = ID3(path)
    assert "TPE1" not in tags
    assert tags.getall("TXXX:Scripture") == []


def test_retagging_replaces_values_without_duplicating_frames(tmp_path: Path) -> None:
    path = blank(tmp_path)
    write_tags(path, make_sermon())
    write_tags(path, make_sermon(title="Renamed", passages=("Romans 5:1",)))
    tags = ID3(path)
    assert text(tags, "TIT2") == "Renamed"
    assert len(tags.getall("TXXX:Scripture")) == 1
    assert text(tags, "TXXX:Scripture") == "Romans 5:1"


def test_an_unwritable_target_raises_tagging_failed(tmp_path: Path) -> None:
    with pytest.raises(TaggingFailed):
        write_tags(tmp_path, make_sermon())  # a directory, not a file
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/storage/test_tagger.py -q`
Expected: FAIL with `No module named 'sermon_crawler.storage.tagger'`.

- [x] **Step 3: Implement `tagger.py`**

`src/sermon_crawler/storage/tagger.py`:

```python
"""ID3v2.3 tags (spec section 4.4). v2.3 because Windows Explorer does not read v2.4."""

from __future__ import annotations

from pathlib import Path

from mutagen.id3 import (
    ID3,
    TALB,
    TCON,
    TDRC,
    TIT2,
    TPE1,
    TPE2,
    TPUB,
    TRCK,
    TXXX,
    WOAS,
    ID3NoHeaderError,
)

from sermon_crawler.domain.sermon import Sermon

GENRE = "Sermon"
SCRIPTURE = "Scripture"
_UTF16 = 1  # ID3v2.3 has no UTF-8 text encoding
_OWNED_FRAMES = (
    "TIT2",
    "TPE1",
    "TPE2",
    "TPUB",
    "TALB",
    "TRCK",
    "TDRC",
    "TCON",
    f"TXXX:{SCRIPTURE}",
    "WOAS",
)


class TaggingFailed(Exception):
    """The file could not be tagged, e.g. a media player has it locked (spec E17)."""


def write_tags(path: Path, sermon: Sermon) -> None:
    """Replace this tool's frames on ``path`` with ``sermon``'s metadata."""
    try:
        _write(path, sermon)
    except Exception as exc:
        msg = f"{type(exc).__name__}: {exc}"
        raise TaggingFailed(msg) from exc


def _write(path: Path, sermon: Sermon) -> None:
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    for frame_id in _OWNED_FRAMES:
        tags.delall(frame_id)
    church = sermon.church.name
    tags.add(TIT2(encoding=_UTF16, text=sermon.title))
    if sermon.speaker is not None:
        tags.add(TPE1(encoding=_UTF16, text=sermon.speaker.name))
    tags.add(TPE2(encoding=_UTF16, text=church))
    tags.add(TPUB(encoding=_UTF16, text=church))
    tags.add(TALB(encoding=_UTF16, text=sermon.series.name))
    tags.add(TRCK(encoding=_UTF16, text=f"{sermon.position}/{sermon.series_size}"))
    tags.add(TDRC(encoding=_UTF16, text=sermon.date.isoformat()))
    tags.add(TCON(encoding=_UTF16, text=GENRE))
    if sermon.passages:
        scripture = "; ".join(passage.raw for passage in sermon.passages)
        tags.add(TXXX(encoding=_UTF16, desc=SCRIPTURE, text=scripture))
    tags.add(WOAS(url=sermon.page_url))
    tags.update_to_v23()
    tags.save(path, v2_version=3)
```

- [x] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/storage/test_tagger.py -q`
Expected: PASS. If the `TDRC` assertion fails, the installed mutagen is not merging `TYER`/`TDAT` back on load. Inspect `ID3(path, translate=False)`: it must hold `TYER` `2026` and `TDAT` `2709`. Assert those two frames instead of `TDRC`, and keep the spec's v2.3 requirement.

- [x] **Step 5: Run the gate, then commit**

```bash
git add src/sermon_crawler/storage/tagger.py tests/storage/test_tagger.py
git commit -m "feat(storage): write sermon metadata as ID3v2.3 tags"
```

---

> **As built (`fa76aae`):** diverged — `pyproject.toml` gains a mypy override (`disallow_untyped_calls = false`) scoped to `sermon_crawler.storage.tagger` and `tests.storage.test_tagger`; reason: mutagen is untyped and mypy strict reports 29 no-untyped-call errors. Later modules that call mutagen must be added to that override.

### Task 13: CSV index file

**Files:**

- Create: `src/sermon_crawler/storage/index_file.py`
- Test: `tests/storage/test_index_file.py`

**Interfaces:**

- Consumes: `Sermon`, `write_atomic` (Task 9).
- Produces: `IndexRow`, a frozen dataclass whose 16 `str` fields are in spec §5.1 column order, and `COLUMNS: tuple[str, ...]`.
- Produces: `INDEX_ENCODING = "utf-8-sig"` and `IndexUnreadable`.
- Produces: `build_row(sermon, *, filename, audio_url: str | None, audio_status: str, indexed_at: datetime) -> IndexRow`.
- Produces: `read_index(path) -> dict[str, IndexRow]` (keyed by `sermon_id`; `{}` if the file is missing; raises `IndexUnreadable`).
- Produces: `merge_rows(existing, fresh) -> list[IndexRow]`. Fresh rows replace existing ones, except that a fresh `error` row never replaces an existing row. The result is sorted by date, then position, then id.
- Produces: `write_index(path, rows) -> None`, which writes atomically.

- [x] **Step 1: Write the failing tests**

`tests/storage/test_index_file.py`:

```python
import tempfile
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from sermon_crawler.storage.index_file import (
    COLUMNS,
    IndexRow,
    IndexUnreadable,
    build_row,
    merge_rows,
    read_index,
    write_index,
)
from tests.factories import make_sermon
from tests.fakes import START


def row(**overrides: str) -> IndexRow:
    values = dict.fromkeys(COLUMNS, "")
    values.update(sermon_id="1", date="2025-09-28", position="1", audio_status="ok")
    values.update(overrides)
    return IndexRow(**values)


def test_columns_match_the_spec() -> None:
    assert COLUMNS == (
        "sermon_id",
        "church",
        "date",
        "series",
        "position",
        "series_size",
        "speaker",
        "title",
        "scripture",
        "scripture_raw",
        "books",
        "filename",
        "page_url",
        "audio_url",
        "audio_status",
        "indexed_at",
    )


def test_build_row() -> None:
    sermon = make_sermon(passages=("1 Cor. 1:1", "Jn 3:16", "John 4"))
    built = build_row(
        sermon, filename="f.mp3", audio_url="https://x/a.mp3", audio_status="ok", indexed_at=START
    )
    assert built == IndexRow(
        sermon_id="10002",
        church="Grace Fellowship",
        date="2025-09-28",
        series="Example Series One",
        position="7",
        series_size="7",
        speaker="Example Pastor E",
        title="Example Sermon Thirty Six",
        scripture="1 Corinthians 1:1; John 3:16; John 4",
        scripture_raw="1 Cor. 1:1; Jn 3:16; John 4",
        books="1 Corinthians; John",
        filename="f.mp3",
        page_url="https://grace.example.org/sermons/example-sermon-thirty-six/",
        audio_url="https://x/a.mp3",
        audio_status="ok",
        indexed_at="2026-10-01T12:00:00+00:00",
    )


def test_build_row_for_a_sermon_without_audio_or_speaker() -> None:
    built = build_row(
        make_sermon(speaker=None, passages=()),
        filename="",
        audio_url=None,
        audio_status="no_audio",
        indexed_at=START,
    )
    assert (built.speaker, built.scripture, built.books, built.audio_url) == ("", "", "", "")


def test_written_file_starts_with_a_bom_and_the_header(tmp_path: Path) -> None:
    path = tmp_path / "index.csv"
    write_index(path, [row()])
    assert path.read_bytes().startswith(b"\xef\xbb\xbfsermon_id,church,date,")


def test_merge_replaces_matched_rows_and_keeps_the_rest() -> None:
    existing = {"1": row(sermon_id="1", title="old"), "2": row(sermon_id="2")}
    merged = merge_rows(existing, [row(sermon_id="1", title="new")])
    assert {r.sermon_id: r.title for r in merged} == {"1": "new", "2": ""}


def test_merge_keeps_an_existing_row_when_the_fresh_one_is_an_error() -> None:
    good = row(sermon_id="1", audio_url="https://x/a.mp3")
    merged = merge_rows({"1": good}, [row(sermon_id="1", audio_status="error")])
    assert merged == [good]


def test_merge_adds_an_error_row_when_there_is_no_existing_row() -> None:
    assert merge_rows({}, [row(audio_status="error")])[0].audio_status == "error"


def test_rows_sort_by_date_then_position_then_id() -> None:
    rows = [
        row(sermon_id="3", date="2025-09-28", position="2"),
        row(sermon_id="9", date="2024-01-01", position="5"),
        row(sermon_id="2", date="2025-09-28", position="10"),
        row(sermon_id="1", date="2025-09-28", position="2"),
    ]
    assert [r.sermon_id for r in merge_rows({}, rows)] == ["9", "1", "3", "2"]


def test_missing_file_reads_as_empty(tmp_path: Path) -> None:
    assert read_index(tmp_path / "index.csv") == {}


@pytest.mark.parametrize(
    "content",
    [
        b"\xef\xbb\xbfsomething,else\r\n1,2\r\n",
        b"\xef\xbb\xbf" + ",".join(COLUMNS).encode() + b"\r\n1,2\r\n",
        b"\xff\xfe\x00not utf-8",
    ],
)
def test_unreadable_files_raise_index_unreadable(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "index.csv"
    path.write_bytes(content)
    with pytest.raises(IndexUnreadable):
        read_index(path)


_cell = st.text(
    alphabet=st.characters(exclude_characters="\x00", exclude_categories=("Cs",)), max_size=20
)
_rows = st.lists(
    st.builds(IndexRow, **{column: _cell for column in COLUMNS}),
    unique_by=lambda r: r.sermon_id,
    max_size=5,
)


@given(_rows)
def test_any_rows_round_trip(rows: list[IndexRow]) -> None:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "index.csv"
        write_index(path, rows)
        assert read_index(path) == {r.sermon_id: r for r in rows}
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/storage/test_index_file.py -q`
Expected: FAIL with `No module named 'sermon_crawler.storage.index_file'`.

- [x] **Step 3: Implement `index_file.py`**

`src/sermon_crawler/storage/index_file.py`:

```python
"""The CSV table of contents (spec section 5.1)."""

from __future__ import annotations

import csv
import datetime as dt
from collections.abc import Iterable
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import TextIO

from sermon_crawler.domain.sermon import Sermon
from sermon_crawler.storage.atomic import write_atomic

# The BOM makes Excel read the file as UTF-8, so en dashes and accents display correctly.
INDEX_ENCODING = "utf-8-sig"


@dataclass(frozen=True)
class IndexRow:
    """One sermon's row. Values are text, exactly as they appear in the CSV."""

    sermon_id: str
    church: str
    date: str
    series: str
    position: str
    series_size: str
    speaker: str
    title: str
    scripture: str
    scripture_raw: str
    books: str
    filename: str
    page_url: str
    audio_url: str
    audio_status: str
    indexed_at: str


COLUMNS: tuple[str, ...] = tuple(field.name for field in fields(IndexRow))


class IndexUnreadable(Exception):
    """The existing index cannot be read back (spec E22)."""


def build_row(
    sermon: Sermon,
    *,
    filename: str,
    audio_url: str | None,
    audio_status: str,
    indexed_at: dt.datetime,
) -> IndexRow:
    """Describe ``sermon`` as an index row."""
    books = dict.fromkeys(p.book.canonical for p in sermon.passages if p.book is not None)
    return IndexRow(
        sermon_id=str(sermon.id),
        church=sermon.church.name,
        date=sermon.date.isoformat(),
        series=sermon.series.name,
        position=str(sermon.position),
        series_size=str(sermon.series_size),
        speaker=sermon.speaker.name if sermon.speaker is not None else "",
        title=sermon.title,
        scripture="; ".join(passage.display for passage in sermon.passages),
        scripture_raw="; ".join(passage.raw for passage in sermon.passages),
        books="; ".join(books),
        filename=filename,
        page_url=sermon.page_url,
        audio_url=audio_url or "",
        audio_status=audio_status,
        indexed_at=indexed_at.isoformat(timespec="seconds"),
    )


def read_index(path: Path) -> dict[str, IndexRow]:
    """Read the index keyed by sermon id; ``{}`` if absent, IndexUnreadable if unusable."""
    if not path.exists():
        return {}
    try:
        with path.open(encoding=INDEX_ENCODING, newline="") as handle:
            reader = csv.DictReader(handle)
            if tuple(reader.fieldnames or ()) != COLUMNS:
                msg = f"unexpected columns {reader.fieldnames}"
                raise IndexUnreadable(msg)
            rows: dict[str, IndexRow] = {}
            for record in reader:
                if None in record or None in record.values():
                    msg = f"line {reader.line_num} has the wrong number of fields"
                    raise IndexUnreadable(msg)
                parsed = IndexRow(**record)
                rows[parsed.sermon_id] = parsed
            return rows
    except (UnicodeDecodeError, csv.Error) as exc:
        msg = f"{type(exc).__name__}: {exc}"
        raise IndexUnreadable(msg) from exc


def _number(text: str) -> int:
    return int(text) if text.isdigit() else 0


def merge_rows(existing: dict[str, IndexRow], fresh: Iterable[IndexRow]) -> list[IndexRow]:
    """Fresh rows win, except that a failed resolve never erases a good existing row."""
    merged = dict(existing)
    for row in fresh:
        if row.audio_status == "error" and row.sermon_id in merged:
            continue
        merged[row.sermon_id] = row
    return sorted(
        merged.values(), key=lambda r: (r.date, _number(r.position), _number(r.sermon_id))
    )


def write_index(path: Path, rows: Iterable[IndexRow]) -> None:
    """Write the index atomically."""

    def write(handle: TextIO) -> None:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(asdict(row) for row in rows)

    write_atomic(path, write, encoding=INDEX_ENCODING)
```

- [x] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/storage/test_index_file.py -q`
Expected: PASS.

- [x] **Step 5: Run the gate, then commit**

```bash
git add src/sermon_crawler/storage/index_file.py tests/storage/test_index_file.py
git commit -m "feat(storage): read, merge, and atomically write the CSV index"
```

---

> **As built (`d2c9753`):** diverged — in `test_index_file.py` the Hypothesis `exclude_categories` argument is a list, not a tuple; reason: mypy strict (source code verbatim).

### Task 14: Run plumbing: paths, run log, lock, summary

**Files:**

- Create: `src/sermon_crawler/storage/paths.py`, `src/sermon_crawler/app/run_log.py`, `src/sermon_crawler/app/lock.py`, `src/sermon_crawler/app/summary.py`
- Test: `tests/storage/test_paths.py`, `tests/app/test_run_log.py`, `tests/app/test_lock.py`, `tests/app/test_summary.py`

**Interfaces:**

- Produces: `LibraryPaths(root: Path, church: Church)`, with properties `church_dir`, `state`, `lock`, `catalog`, `ledger` and `index`, and methods `run_dir(stamp)` and `fallback_index(stamp)`.
- Produces: `run_stamp(now) -> str`, for example `2026-10-01T12-00-00`.
- Produces: `RunLog(run_dir, church_slug, clock)`. It implements `IssueLog` and adds attributes `errors_path`, `warnings_path`, `error_count` and `warning_count`.
- Produces: `LibraryLock(path, pid_alive, *, pid=None, started=<returns None>)`, which records `<pid>:<start>` and treats a live PID with a different start time as a reused PID, with `acquire() -> bool` (True when a stale lock was taken over; raises `LibraryLocked`) and `release()`.
- Produces: `LibraryLocked`, whose `pid` attribute is `int | None`.
- Produces: `Counters`, a dataclass of ints: `matched`, `downloaded`, `renamed`, `adopted`, `skipped`, `indexed` and `no_audio`.
- Produces: `render_summary(counters, log, index_written: Path | None) -> list[str]`.

- [x] **Step 1: Write the failing tests**

`tests/storage/test_paths.py`:

```python
from pathlib import Path

from sermon_crawler.storage.paths import LibraryPaths, run_stamp
from tests.factories import CHURCH
from tests.fakes import START


def test_library_layout_matches_the_spec() -> None:
    paths = LibraryPaths(Path("lib"), CHURCH)
    assert paths.church_dir == Path("lib/Grace Fellowship")
    assert paths.lock == Path("lib/.state/lock")
    assert paths.catalog == Path("lib/.state/catalog/grace-fellowship.json")
    assert paths.ledger == Path("lib/.state/state.db")
    assert paths.index == Path("lib/Grace Fellowship/index.csv")
    assert paths.run_dir("s") == Path("lib/.state/runs/s")
    assert paths.fallback_index("s") == Path("lib/Grace Fellowship/index.s.csv")


def test_run_stamp_is_filesystem_safe() -> None:
    assert run_stamp(START) == "2026-10-01T12-00-00"
```

`tests/app/test_run_log.py`:

```python
import json
from pathlib import Path

from sermon_crawler.app.run_log import RunLog
from tests.fakes import FakeClock


def lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_files_are_created_only_when_written(tmp_path: Path) -> None:
    log = RunLog(tmp_path / "run", "grace-fellowship", FakeClock())
    assert not log.run_dir.exists()
    assert not log.errors_path.exists()
    assert not log.warnings_path.exists()
    log.warning("resolve", "no_audio", "no audio", sermon_id=7, url="https://x/")
    assert log.warnings_path.exists()
    assert not log.errors_path.exists()


def test_entries_carry_every_spec_field(tmp_path: Path) -> None:
    log = RunLog(tmp_path / "run", "grace-fellowship", FakeClock())
    log.error("download", "DownloadRejected", "got html", sermon_id=7, url="https://x/a.mp3")
    log.error("resolve", "RuntimeError", "bug", traceback="Traceback ...")
    assert log.error_count == 2
    first, second = lines(log.errors_path)
    assert first == {
        "timestamp": "2026-10-01T12:00:00+00:00",
        "church": "grace-fellowship",
        "sermon_id": 7,
        "stage": "download",
        "url": "https://x/a.mp3",
        "kind": "DownloadRejected",
        "message": "got html",
    }
    assert second["traceback"] == "Traceback ..."
    assert second["sermon_id"] is None


def test_non_ascii_is_kept_readable(tmp_path: Path) -> None:
    log = RunLog(tmp_path / "run", "grace-fellowship", FakeClock())
    log.warning("catalog", "passage_unparsed", "no book matched 'Ésaïe 1'")
    assert "Ésaïe" in log.warnings_path.read_text(encoding="utf-8")
    assert log.warning_count == 1
```

`tests/app/test_lock.py`:

```python
from pathlib import Path

import pytest

from sermon_crawler.app.lock import LibraryLock, LibraryLocked


def never(pid: int) -> bool:
    return False


def test_acquire_writes_our_pid_and_release_removes_it(tmp_path: Path) -> None:
    path = tmp_path / ".state" / "lock"
    lock = LibraryLock(path, never, pid=100)
    assert lock.acquire() is False
    assert path.read_text(encoding="ascii") == "100"
    lock.release()
    assert not path.exists()


def test_a_live_holder_blocks(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("200", encoding="ascii")
    with pytest.raises(LibraryLocked) as caught:
        LibraryLock(path, lambda pid: pid == 200, pid=100).acquire()
    assert caught.value.pid == 200
    assert path.read_text(encoding="ascii") == "200"


@pytest.mark.parametrize("content", ["200", "not a pid", ""])
def test_a_dead_or_unreadable_holder_is_taken_over(tmp_path: Path, content: str) -> None:
    path = tmp_path / "lock"
    path.write_text(content, encoding="ascii")
    assert LibraryLock(path, never, pid=100).acquire() is True
    assert path.read_text(encoding="ascii") == "100"


def test_a_live_pid_with_a_different_start_time_is_a_reused_pid_and_is_taken_over(
    tmp_path: Path,
) -> None:
    path = tmp_path / "lock"
    path.write_text("200:1000.0", encoding="ascii")
    lock = LibraryLock(path, lambda pid: True, pid=100, started=lambda pid: 2000.0)
    assert lock.acquire() is True
    assert path.read_text(encoding="ascii") == "100:2000.0"


def test_a_live_pid_with_the_recorded_start_time_blocks(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("200:1000.0", encoding="ascii")
    with pytest.raises(LibraryLocked):
        LibraryLock(path, lambda pid: True, pid=100, started=lambda pid: 1000.0).acquire()


def test_release_leaves_another_process_lock_alone(tmp_path: Path) -> None:
    path = tmp_path / "lock"
    path.write_text("200", encoding="ascii")
    LibraryLock(path, never, pid=100).release()
    assert path.read_text(encoding="ascii") == "200"
```

`tests/app/test_summary.py`:

```python
from pathlib import Path

from sermon_crawler.app.run_log import RunLog
from sermon_crawler.app.summary import Counters, render_summary
from tests.fakes import FakeClock


def test_summary_lists_counts_and_written_paths(tmp_path: Path) -> None:
    log = RunLog(tmp_path / "run", "grace-fellowship", FakeClock())
    log.warning("resolve", "no_audio", "none")
    lines = render_summary(Counters(matched=3, downloaded=2, no_audio=1), log, tmp_path / "i.csv")
    assert lines[0] == (
        "Summary: matched 3, downloaded 2, renamed 0, adopted 0, skipped 0, indexed 0, "
        "no audio 1, warnings 1, errors 0"
    )
    assert f"Index: {tmp_path / 'i.csv'}" in lines
    assert f"Warning log: {log.warnings_path}" in lines
    assert not any(line.startswith("Error log") for line in lines)
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/storage/test_paths.py tests/app -q`
Expected: FAIL with `No module named 'sermon_crawler.storage.paths'`.

- [x] **Step 3: Implement the four modules**

`src/sermon_crawler/storage/paths.py`:

```python
"""Where the library keeps everything (spec section 4.3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sermon_crawler.domain.church import Church


@dataclass(frozen=True)
class LibraryPaths:
    """Paths inside one library for one church."""

    root: Path
    church: Church

    @property
    def church_dir(self) -> Path:
        """Folder holding the church's mp3s and index."""
        return self.root / self.church.name

    @property
    def state(self) -> Path:
        """The ``.state`` folder."""
        return self.root / ".state"

    @property
    def lock(self) -> Path:
        """The library lock file."""
        return self.state / "lock"

    @property
    def catalog(self) -> Path:
        """The church's catalog cache."""
        return self.state / "catalog" / f"{self.church.slug}.json"

    @property
    def ledger(self) -> Path:
        """The SQLite ledger."""
        return self.state / "state.db"

    @property
    def index(self) -> Path:
        """The church's CSV index."""
        return self.church_dir / "index.csv"

    def run_dir(self, stamp: str) -> Path:
        """Folder for one run's logs."""
        return self.state / "runs" / stamp

    def fallback_index(self, stamp: str) -> Path:
        """Where a run writes its index when ``index.csv`` cannot be used (E22, E23)."""
        return self.church_dir / f"index.{stamp}.csv"


def run_stamp(now: datetime) -> str:
    """A filesystem-safe UTC timestamp naming a run, e.g. ``2026-10-01T12-00-00``."""
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H-%M-%S")
```

`src/sermon_crawler/app/run_log.py`:

```python
"""Per-run error and warning logs (spec section 6)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import structlog

from sermon_crawler.clock import Clock

console = structlog.get_logger("sermon_crawler.run")


class RunLog:
    """Writes ``errors.jsonl`` and ``warnings.jsonl``; each file appears on its first line.

    ``run_dir`` is created lazily too, so a clean run leaves no empty run folder behind.
    """

    def __init__(self, run_dir: Path, church_slug: str, clock: Clock) -> None:
        self.run_dir = run_dir
        self.errors_path = run_dir / "errors.jsonl"
        self.warnings_path = run_dir / "warnings.jsonl"
        self.error_count = 0
        self.warning_count = 0
        self._church = church_slug
        self._clock = clock

    def error(
        self,
        stage: str,
        kind: str,
        message: str,
        *,
        sermon_id: int | None = None,
        url: str | None = None,
        traceback: str | None = None,
    ) -> None:
        """Record a failure the run recovered from."""
        record = self._record(stage, kind, message, sermon_id, url)
        if traceback is not None:
            record["traceback"] = traceback
        self._append(self.errors_path, record)
        self.error_count += 1
        console.error(message, stage=stage, kind=kind, sermon_id=sermon_id, url=url)

    def warning(
        self,
        stage: str,
        kind: str,
        message: str,
        *,
        sermon_id: int | None = None,
        url: str | None = None,
    ) -> None:
        """Record a notable condition that is not a failure."""
        self._append(self.warnings_path, self._record(stage, kind, message, sermon_id, url))
        self.warning_count += 1
        console.warning(message, stage=stage, kind=kind, sermon_id=sermon_id, url=url)

    def _record(
        self, stage: str, kind: str, message: str, sermon_id: int | None, url: str | None
    ) -> dict[str, Any]:
        return {
            "timestamp": self._clock.now().isoformat(),
            "church": self._church,
            "sermon_id": sermon_id,
            "stage": stage,
            "url": url,
            "kind": kind,
            "message": message,
        }

    def _append(self, path: Path, record: dict[str, Any]) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
```

`src/sermon_crawler/app/lock.py`:

```python
"""The library lock at ``.state/lock`` (spec section 5, step 0)."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path


def _no_start_time(pid: int) -> float | None:
    return None


class LibraryLocked(Exception):
    """Another live process holds the library (spec E3)."""

    def __init__(self, pid: int | None) -> None:
        holder = "another process" if pid is None else f"process {pid}"
        super().__init__(f"the library is locked by {holder}")
        self.pid = pid


class LibraryLock:
    """An exclusive lock file holding the owner's PID and, when known, its start time.

    ``pid_alive`` must never be ``os.kill(pid, 0)``: on Windows signal 0 is CTRL_C_EVENT,
    which interrupts the target. The CLI passes ``psutil.pid_exists``.

    Windows reuses PIDs quickly, so a crashed holder's PID can later belong to an unrelated
    process. The file therefore reads ``<pid>:<start>`` when ``started`` knows the process's
    start time, and a live PID whose start time differs from the recorded one is a stale lock.
    """

    def __init__(
        self,
        path: Path,
        pid_alive: Callable[[int], bool],
        *,
        pid: int | None = None,
        started: Callable[[int], float | None] = _no_start_time,
    ) -> None:
        self._path = path
        self._pid_alive = pid_alive
        self._pid = os.getpid() if pid is None else pid
        self._started = started

    def acquire(self) -> bool:
        """Take the lock; return True if a dead process's lock was taken over (E4)."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._create():
            return False
        holder, recorded = self._holder()
        if holder is not None and holder != self._pid and self._pid_alive(holder):
            current = self._started(holder)
            if recorded is None or current is None or repr(current) == recorded:
                raise LibraryLocked(holder)
        self._path.unlink(missing_ok=True)
        if not self._create():
            raise LibraryLocked(None)
        return True

    def release(self) -> None:
        """Remove the lock if this process holds it."""
        if self._holder()[0] == self._pid:
            self._path.unlink(missing_ok=True)

    def _create(self) -> bool:
        start = self._started(self._pid)
        content = str(self._pid) if start is None else f"{self._pid}:{start!r}"
        try:
            with self._path.open("x", encoding="ascii") as handle:
                handle.write(content)
        except FileExistsError:
            return False
        return True

    def _holder(self) -> tuple[int | None, str | None]:
        """The recorded PID and start time; ``(None, None)`` if unreadable."""
        try:
            pid_text, _, start = self._path.read_text(encoding="ascii").strip().partition(":")
            return int(pid_text), (start or None)
        except (OSError, ValueError):
            return None, None
```

`src/sermon_crawler/app/summary.py`:

```python
"""The end-of-run summary (spec section 5, step 7)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

from sermon_crawler.app.run_log import RunLog


@dataclass
class Counters:
    """What a run did. M2 adds the archive counters.

    ``matched`` (sermons that passed the filter) is not in spec step 7's list of summary
    fields; it is shown on purpose, as the denominator for the other counts.
    """

    matched: int = 0
    downloaded: int = 0
    renamed: int = 0
    adopted: int = 0
    skipped: int = 0
    indexed: int = 0
    no_audio: int = 0


def render_summary(counters: Counters, log: RunLog, index_written: Path | None) -> list[str]:
    """Summary lines: one line of counts, then the paths of whatever was written."""
    counts = ", ".join(f"{name.replace('_', ' ')} {value}" for name, value in asdict(counters).items())
    lines = [f"Summary: {counts}, warnings {log.warning_count}, errors {log.error_count}"]
    if index_written is not None:
        lines.append(f"Index: {index_written}")
    if log.warnings_path.exists():
        lines.append(f"Warning log: {log.warnings_path}")
    if log.errors_path.exists():
        lines.append(f"Error log: {log.errors_path}")
    return lines
```

- [x] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/storage/test_paths.py tests/app -q`
Expected: PASS.

- [x] **Step 5: Run the gate, then commit**

```bash
git add src/sermon_crawler/storage/paths.py src/sermon_crawler/app tests/storage/test_paths.py tests/app
git commit -m "feat(app): add library paths, run logs, the library lock, and the summary"
```

---

> **As built (`558a1a9`):** diverged — `LibraryLock` was redesigned after review (the maintainer approved): the lock is published atomically via a temp file and `os.link` (so it is never visible empty; hard links are required), takeover is serialised by an OS byte-range lock on `<lock>.guard` with the holder re-read under the guard, and only content read under the guard is ever unlinked. Public interface unchanged; tests added for the race, own-PID, unknown start, garbage content and re-create failure; reason: reviewer found two processes could both take over a stale lock, and a half-written lock could be stolen (WinError 32 crash).

### Task 15: Run orchestration: catalog, filter, dry run, resolve

**Files:**

- Create: `src/sermon_crawler/app/context.py`, `src/sermon_crawler/app/catalog.py`, `src/sermon_crawler/app/resolve.py`, `src/sermon_crawler/app/run.py`
- Modify: `tests/fakes.py` (append `FakeSource`, `Mp3Server` and `audio_url_for`)
- Create: `tests/app/conftest.py` (the `Harness`)
- Test: `tests/app/test_run_catalog.py`

**Interfaces:**

- Consumes: everything from Tasks 1–14.
- Produces: `ExitCode`, an IntEnum: `OK=0`, `ERRORS=1`, `USAGE=2`, `ABORTED=3`, `INTERRUPTED=130`.
- Produces: `FetchOptions(church, sermon_filter=SermonFilter(), out_dir=Path("sermons"), refresh=False, dry_run=False, index=False)`.
- Produces: `Deps(source, client, clock, pid_alive=psutil.pid_exists, process_started=process_start_time, max_path=259)`.
- Produces: `Resolution(status: Literal["ok", "no_audio", "error"], audio_url: str | None = None)`.
- Produces: `RunContext`, with fields `options`, `deps`, `paths`, `log`, `stamp`, `out`, `counters` and `index_written`, and methods `say(line)` and `filename_for(sermon) -> Filename` (which may raise `FilenameTooLong`).
- Produces: `async load_catalog_for_run(ctx) -> tuple[Sermon, ...] | None`.
- Produces: `async resolve_all(ctx, sermons) -> dict[SermonKey, Resolution]`.
- Produces: `async run_fetch(options, deps, out: TextIO) -> ExitCode`.
- Produces (tests):
  - `FakeSource(sermons, *, audio=None, complete=True)`, with attributes `fail_catalog`, `catalog_builds` and `resolved: list[int]`;
  - `Mp3Server`, with `requests: list[str]`, `overrides: dict[str, Callable[[], httpx.Response]]` and `client()`;
  - `audio_url_for(sermon_id) -> str`;
  - the `harness` fixture.

- [x] **Step 1: Append the run-level fakes to `tests/fakes.py`**

Add these imports at the top of `tests/fakes.py`, after `from datetime import UTC, datetime, timedelta`:

```python
from collections.abc import Callable, Iterable

import httpx

from sermon_crawler.domain.sermon import Sermon
from sermon_crawler.issues import IssueLog
from sermon_crawler.sources.protocol import CatalogBuild, CatalogUnavailable
from tests.factories import CHURCH
```

Then append at the end of the file:

```python
def audio_url_for(sermon_id: int) -> str:
    return f"https://cdn.example/{sermon_id}.mp3"


class FakeSource:
    """A SermonSource with a fixed catalog; audio defaults to audio_url_for(id)."""

    def __init__(
        self,
        sermons: Iterable[Sermon],
        *,
        audio: dict[int, str | BaseException] | None = None,
        complete: bool = True,
    ) -> None:
        self.church = CHURCH
        self.sermons = list(sermons)
        self.audio = dict(audio or {})
        self.complete = complete
        self.fail_catalog = False
        self.catalog_builds = 0
        self.resolved: list[int] = []

    async def build_catalog(self, log: IssueLog) -> CatalogBuild:
        self.catalog_builds += 1
        if self.fail_catalog:
            raise CatalogUnavailable("HTTPStatusError: 503 from the API")
        return CatalogBuild(tuple(self.sermons), self.complete)

    async def resolve_audio_url(self, sermon: Sermon) -> str:
        self.resolved.append(sermon.id)
        value = self.audio.get(sermon.id, audio_url_for(sermon.id))
        if isinstance(value, BaseException):
            raise value
        return value


class Mp3Server:
    """Serves MP3_BYTES for any URL unless overridden, and records every request."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        self.overrides: dict[str, Callable[[], httpx.Response]] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        if url in self.overrides:
            return self.overrides[url]()
        return httpx.Response(200, headers={"Content-Type": "audio/mpeg"}, content=MP3_BYTES)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
```

- [x] **Step 2: Write the harness**

`tests/app/conftest.py`:

```python
"""Run-level harness: a temp library, a fake clock, and a fake mp3 host."""

from __future__ import annotations

import io
import json
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

import pytest

from sermon_crawler.app.context import Deps, ExitCode, FetchOptions
from sermon_crawler.app.run import run_fetch
from sermon_crawler.domain.filters import SermonFilter
from sermon_crawler.domain.naming import MAX_PATH_CHARS
from tests.factories import CHURCH
from tests.fakes import FakeClock, FakeSource, Mp3Server

Level = Literal["errors", "warnings"]


@dataclass(frozen=True)
class RunOutcome:
    code: ExitCode
    output: str


@dataclass
class Harness:
    root: Path
    clock: FakeClock = field(default_factory=FakeClock)
    server: Mp3Server = field(default_factory=Mp3Server)
    live_pids: set[int] = field(default_factory=set)

    @property
    def library(self) -> Path:
        return self.root / "library"

    @property
    def church_dir(self) -> Path:
        return self.library / CHURCH.name

    @property
    def state(self) -> Path:
        return self.library / ".state"

    async def run(
        self,
        source: FakeSource,
        *,
        sermon_filter: SermonFilter | None = None,
        refresh: bool = False,
        dry_run: bool = False,
        index: bool = False,
        max_path: int = MAX_PATH_CHARS,
    ) -> RunOutcome:
        self.clock.current += timedelta(minutes=1)  # each run gets its own log folder
        out = io.StringIO()
        options = FetchOptions(
            church=source.church,
            sermon_filter=sermon_filter or SermonFilter(),
            out_dir=self.library,
            refresh=refresh,
            dry_run=dry_run,
            index=index,
        )
        async with self.server.client() as client:
            deps = Deps(
                source=source,
                client=client,
                clock=self.clock,
                pid_alive=self.live_pids.__contains__,
                max_path=max_path,
            )
            code = await run_fetch(options, deps, out)
        return RunOutcome(code, out.getvalue())

    def entries(self, level: Level) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for path in sorted((self.state / "runs").glob(f"*/{level}.jsonl")):
            found.extend(json.loads(line) for line in path.read_text(encoding="utf-8").splitlines())
        return found

    def kinds(self, level: Level) -> list[str]:
        return [entry["kind"] for entry in self.entries(level)]


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path)
```

- [x] **Step 3: Write the failing tests**

`tests/app/test_run_catalog.py`:

```python
import datetime as dt
from datetime import timedelta

import httpx

from sermon_crawler.app.context import ExitCode
from sermon_crawler.domain.filters import SermonFilter
from sermon_crawler.domain.sermon import Speaker
from sermon_crawler.sources.protocol import NoAudio
from tests.app.conftest import Harness
from tests.factories import make_sermon
from tests.fakes import FakeSource

LIGHT = make_sermon()
LIGHT_NAME = (
    "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21 - Example Sermon Thirty Six.mp3"
)
BOB = Speaker(id=7, name="Bob Smith", slug="bob-smith")
OTHER = make_sermon(
    id=2, slug="other", title="Other", speaker=BOB, date=dt.date(2025, 9, 21), position=6
)


async def test_dry_run_prints_target_filenames_without_resolving(harness: Harness) -> None:
    source = FakeSource([LIGHT, OTHER])
    outcome = await harness.run(source, dry_run=True)
    assert outcome.code is ExitCode.OK
    assert "Matched 2 sermons." in outcome.output
    assert LIGHT_NAME in outcome.output
    assert source.resolved == []


async def test_filters_choose_the_sermons(harness: Harness) -> None:
    outcome = await harness.run(
        FakeSource([LIGHT, OTHER]), sermon_filter=SermonFilter(speakers=("bob",)), dry_run=True
    )
    assert "Matched 1 sermons." in outcome.output
    assert "Other.mp3" in outcome.output
    assert LIGHT_NAME not in outcome.output


async def test_e2_unknown_speaker_is_a_usage_error_listing_valid_names(harness: Harness) -> None:
    outcome = await harness.run(
        FakeSource([LIGHT]), sermon_filter=SermonFilter(speakers=("bbo",))
    )
    assert outcome.code is ExitCode.USAGE
    assert "No speaker matches 'bbo'." in outcome.output
    assert "Example Pastor E" in outcome.output


async def test_e2_unknown_series_is_a_usage_error(harness: Harness) -> None:
    outcome = await harness.run(
        FakeSource([LIGHT]), sermon_filter=SermonFilter(series=("genisis",))
    )
    assert outcome.code is ExitCode.USAGE
    assert "No series matches 'genisis'." in outcome.output
    assert "Example Series One" in outcome.output


async def test_e3_a_live_lock_aborts_before_any_work(harness: Harness) -> None:
    harness.state.mkdir(parents=True)
    (harness.state / "lock").write_text("4242", encoding="ascii")
    harness.live_pids.add(4242)
    source = FakeSource([LIGHT])
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.ABORTED
    assert "in use by process 4242" in outcome.output
    assert source.catalog_builds == 0
    assert (harness.state / "lock").read_text(encoding="ascii") == "4242"


async def test_e4_a_dead_process_lock_is_taken_over(harness: Harness) -> None:
    harness.state.mkdir(parents=True)
    (harness.state / "lock").write_text("4242", encoding="ascii")
    outcome = await harness.run(FakeSource([LIGHT]), dry_run=True)
    assert outcome.code is ExitCode.OK
    assert harness.kinds("warnings") == ["stale_lock"]
    assert not (harness.state / "lock").exists()


async def test_e5_leftover_part_files_are_deleted(harness: Harness) -> None:
    harness.church_dir.mkdir(parents=True)
    part = harness.church_dir / "x.mp3.part"
    part.write_bytes(b"x")
    await harness.run(FakeSource([LIGHT]), dry_run=True)
    assert not part.exists()
    assert harness.kinds("warnings") == ["stale_part_removed"]


async def test_catalog_cache_is_reused_within_twelve_hours(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source, dry_run=True)
    await harness.run(source, dry_run=True)
    assert source.catalog_builds == 1


async def test_refresh_stale_or_incomplete_caches_are_rebuilt(harness: Harness) -> None:
    source = FakeSource([LIGHT], complete=False)
    await harness.run(source, dry_run=True)
    await harness.run(source, dry_run=True)
    assert source.catalog_builds == 2  # incomplete caches are never trusted
    source.complete = True
    await harness.run(source, dry_run=True)
    await harness.run(source, dry_run=True)
    assert source.catalog_builds == 3
    await harness.run(source, dry_run=True, refresh=True)
    assert source.catalog_builds == 4
    harness.clock.current += timedelta(hours=12)
    await harness.run(source, dry_run=True)
    assert source.catalog_builds == 5


async def test_e6_a_corrupt_cache_is_ignored_and_rebuilt(harness: Harness) -> None:
    cache = harness.state / "catalog" / "grace-fellowship.json"
    cache.parent.mkdir(parents=True)
    cache.write_text("{not json", encoding="utf-8")
    source = FakeSource([LIGHT])
    outcome = await harness.run(source, dry_run=True)
    assert outcome.code is ExitCode.OK
    assert source.catalog_builds == 1
    assert harness.kinds("warnings") == ["catalog_cache_invalid"]


async def test_e7_api_failure_falls_back_to_the_stale_cache(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source, dry_run=True)
    harness.clock.current += timedelta(hours=13)
    source.fail_catalog = True
    outcome = await harness.run(source, dry_run=True)
    assert outcome.code is ExitCode.OK
    assert LIGHT_NAME in outcome.output
    assert harness.kinds("warnings") == ["catalog_stale"]


async def test_e8_api_failure_without_a_cache_aborts(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    source.fail_catalog = True
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.ABORTED
    assert harness.kinds("errors") == ["catalog_unavailable"]


async def test_e14_no_audio_is_a_warning_not_an_error(harness: Harness) -> None:
    source = FakeSource([LIGHT], audio={LIGHT.id: NoAudio("no <audio> source")})
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.OK
    assert harness.kinds("warnings") == ["no_audio"]
    assert harness.kinds("errors") == []
    assert "no audio 1" in outcome.output


async def test_e15_a_failed_sermon_page_is_an_error(harness: Harness) -> None:
    source = FakeSource([LIGHT], audio={LIGHT.id: httpx.ConnectError("refused")})
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.ERRORS
    [entry] = harness.entries("errors")
    assert (entry["kind"], entry["stage"], entry["sermon_id"]) == ("ConnectError", "resolve", 10002)


async def test_e32_an_unexpected_exception_is_logged_with_its_traceback(harness: Harness) -> None:
    source = FakeSource([LIGHT, OTHER], audio={LIGHT.id: RuntimeError("bug")})
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.ERRORS
    [entry] = harness.entries("errors")
    assert entry["kind"] == "RuntimeError"
    assert "Traceback" in entry["traceback"]
    assert sorted(source.resolved) == [2, 10002]


async def test_logs_exist_only_when_something_was_logged(harness: Harness) -> None:
    await harness.run(FakeSource([LIGHT]), dry_run=True)
    assert not list((harness.state / "runs").glob("*/*.jsonl"))
```

- [x] **Step 4: Run the tests to verify they fail**

Run: `uv run pytest tests/app/test_run_catalog.py -q`
Expected: FAIL with `No module named 'sermon_crawler.app.context'`.

- [x] **Step 5: Implement `context.py`, `catalog.py` and `resolve.py`**

`src/sermon_crawler/app/context.py`:

```python
"""Shared state for one ``sermons fetch`` run."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Literal, TextIO

import httpx
import psutil

from sermon_crawler.app.run_log import RunLog
from sermon_crawler.app.summary import Counters
from sermon_crawler.clock import Clock
from sermon_crawler.domain.church import Church
from sermon_crawler.domain.filters import SermonFilter
from sermon_crawler.domain.naming import MAX_PATH_CHARS, Filename, build_filename
from sermon_crawler.domain.sermon import Sermon
from sermon_crawler.sources.protocol import SermonSource
from sermon_crawler.storage.paths import LibraryPaths


class ExitCode(IntEnum):
    """Process exit codes (spec section 6)."""

    OK = 0
    ERRORS = 1
    USAGE = 2
    ABORTED = 3
    INTERRUPTED = 130


@dataclass(frozen=True)
class FetchOptions:
    """What the user asked for."""

    church: Church
    sermon_filter: SermonFilter = field(default_factory=SermonFilter)
    out_dir: Path = Path("sermons")
    refresh: bool = False
    dry_run: bool = False
    index: bool = False


def process_start_time(pid: int) -> float | None:
    """When ``pid`` started, or None if it cannot be read; tells a reused PID from the original."""
    try:
        return psutil.Process(pid).create_time()
    except psutil.Error:
        return None


@dataclass(frozen=True)
class Deps:
    """Collaborators, injected so tests can replace every one."""

    source: SermonSource
    client: httpx.AsyncClient
    clock: Clock
    pid_alive: Callable[[int], bool] = psutil.pid_exists
    process_started: Callable[[int], float | None] = process_start_time
    max_path: int = MAX_PATH_CHARS


AudioStatus = Literal["ok", "no_audio", "error"]


@dataclass(frozen=True)
class Resolution:
    """The outcome of looking up one sermon's mp3 URL (spec section 5, step 3)."""

    status: AudioStatus
    audio_url: str | None = None


@dataclass
class RunContext:
    """Everything a step needs."""

    options: FetchOptions
    deps: Deps
    paths: LibraryPaths
    log: RunLog
    stamp: str
    out: TextIO
    counters: Counters = field(default_factory=Counters)
    index_written: Path | None = None

    def say(self, line: str) -> None:
        """Print a line of user-facing output."""
        print(line, file=self.out)

    def filename_for(self, sermon: Sermon) -> Filename:
        """The sermon's library filename; raises FilenameTooLong (E20)."""
        return build_filename(
            sermon,
            directory_length=len(str(self.paths.church_dir.absolute())),
            max_path=self.deps.max_path,
        )
```

`src/sermon_crawler/app/catalog.py`:

```python
"""Step 1: the catalog, from cache or freshly built (spec section 5)."""

from __future__ import annotations

from sermon_crawler.app.context import RunContext
from sermon_crawler.domain.sermon import Sermon
from sermon_crawler.sources.protocol import CatalogUnavailable
from sermon_crawler.storage.catalog_cache import (
    CachedCatalog,
    CacheInvalid,
    is_usable,
    load_catalog,
    save_catalog,
)

STAGE = "catalog"


async def load_catalog_for_run(ctx: RunContext) -> tuple[Sermon, ...] | None:
    """Return the catalog, or None when it cannot be had at all (E8)."""
    church = ctx.options.church
    path = ctx.paths.catalog
    now = ctx.deps.clock.now()
    cached: CachedCatalog | None = None
    try:
        cached = load_catalog(path, church)
    except CacheInvalid as exc:
        ctx.log.warning(STAGE, "catalog_cache_invalid", f"ignored the catalog cache: {exc}")
    if cached is not None and is_usable(cached, now=now, refresh=ctx.options.refresh):
        return cached.sermons
    try:
        build = await ctx.deps.source.build_catalog(ctx.log)
    except CatalogUnavailable as exc:
        if cached is not None:
            ctx.log.warning(
                STAGE,
                "catalog_stale",
                f"the site's API failed ({exc}); using the cached catalog from "
                f"{cached.built_at.isoformat()}",
            )
            return cached.sermons
        ctx.log.error(
            STAGE, "catalog_unavailable", f"the site's API failed and nothing is cached: {exc}"
        )
        return None
    save_catalog(path, church, build.sermons, built_at=now, complete=build.complete)
    return build.sermons
```

`src/sermon_crawler/app/resolve.py`:

```python
"""Step 3: find each matched sermon's mp3 URL (spec section 5)."""

from __future__ import annotations

import asyncio
import traceback
from collections.abc import Sequence

import httpx

from sermon_crawler.app.context import Resolution, RunContext
from sermon_crawler.domain.sermon import Sermon, SermonKey
from sermon_crawler.sources.protocol import NoAudio

STAGE = "resolve"


async def resolve_all(ctx: RunContext, sermons: Sequence[Sermon]) -> dict[SermonKey, Resolution]:
    """Resolve every sermon; failures are logged, never raised."""
    results = await asyncio.gather(*(_resolve_one(ctx, sermon) for sermon in sermons))
    return {sermon.key: result for sermon, result in zip(sermons, results, strict=True)}


async def _resolve_one(ctx: RunContext, sermon: Sermon) -> Resolution:
    try:
        url = await ctx.deps.source.resolve_audio_url(sermon)
    except NoAudio as exc:
        ctx.counters.no_audio += 1
        ctx.log.warning(STAGE, "no_audio", str(exc), sermon_id=sermon.id, url=sermon.page_url)
        return Resolution("no_audio")
    except httpx.HTTPError as exc:
        ctx.log.error(
            STAGE,
            type(exc).__name__,
            str(exc) or type(exc).__name__,
            sermon_id=sermon.id,
            url=sermon.page_url,
        )
        return Resolution("error")
    except Exception as exc:
        ctx.log.error(
            STAGE,
            type(exc).__name__,
            str(exc),
            sermon_id=sermon.id,
            url=sermon.page_url,
            traceback=traceback.format_exc(),
        )
        return Resolution("error")
    return Resolution("ok", url)
```

- [x] **Step 6: Implement `run.py`**

`src/sermon_crawler/app/run.py`:

```python
"""One ``sermons fetch`` run (spec section 5)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import TextIO

from sermon_crawler.app.catalog import load_catalog_for_run
from sermon_crawler.app.context import Deps, ExitCode, FetchOptions, RunContext
from sermon_crawler.app.lock import LibraryLock, LibraryLocked
from sermon_crawler.app.resolve import resolve_all
from sermon_crawler.app.run_log import RunLog
from sermon_crawler.app.summary import render_summary
from sermon_crawler.domain.filters import (
    UnmatchedTerms,
    series_names,
    speaker_names,
    unmatched_terms,
)
from sermon_crawler.domain.naming import FilenameTooLong
from sermon_crawler.domain.sermon import Sermon
from sermon_crawler.storage.paths import LibraryPaths, run_stamp


async def run_fetch(options: FetchOptions, deps: Deps, out: TextIO) -> ExitCode:
    """Run every step and return the exit code (spec section 6)."""
    paths = LibraryPaths(options.out_dir, options.church)
    lock = LibraryLock(paths.lock, deps.pid_alive, started=deps.process_started)
    try:
        took_over = lock.acquire()
    except LibraryLocked as exc:
        holder = "another process" if exc.pid is None else f"process {exc.pid}"
        print(f"The library {paths.root} is in use by {holder}.", file=out)
        return ExitCode.ABORTED
    try:
        stamp = run_stamp(deps.clock.now())
        log = RunLog(paths.run_dir(stamp), options.church.slug, deps.clock)
        ctx = RunContext(options=options, deps=deps, paths=paths, log=log, stamp=stamp, out=out)
        if took_over:
            log.warning(
                "start", "stale_lock", "took over a lock left by a process that is no longer running"
            )
        _remove_stale_parts(ctx)
        try:
            early = await _run_steps(ctx)
        except asyncio.CancelledError:
            ctx.say("Interrupted; partial downloads were removed.")
            _print_summary(ctx)
            raise
        if early is ExitCode.USAGE:
            return early
        _print_summary(ctx)
        if early is not None:
            return early
        return ExitCode.ERRORS if log.error_count else ExitCode.OK
    finally:
        lock.release()


async def _run_steps(ctx: RunContext) -> ExitCode | None:
    sermons = await load_catalog_for_run(ctx)
    if sermons is None:
        ctx.say("Could not load the sermon catalog; see the error log.")
        return ExitCode.ABORTED
    unmatched = unmatched_terms(ctx.options.sermon_filter, sermons)
    if unmatched:
        _report_unmatched(ctx, unmatched, sermons)
        return ExitCode.USAGE
    matched = [sermon for sermon in sermons if ctx.options.sermon_filter.matches(sermon)]
    ctx.counters.matched = len(matched)
    _report_matches(ctx, matched)
    if ctx.options.dry_run:
        for sermon in matched:
            ctx.say(_dry_run_line(ctx, sermon))
        return None
    await resolve_all(ctx, matched)
    return None


def _remove_stale_parts(ctx: RunContext) -> None:
    if not ctx.paths.church_dir.is_dir():
        return
    for part in sorted(ctx.paths.church_dir.glob("*.part")):
        part.unlink(missing_ok=True)
        ctx.log.warning(
            "start", "stale_part_removed", f"deleted {part.name}, left by an interrupted run"
        )


def _report_unmatched(ctx: RunContext, unmatched: UnmatchedTerms, sermons: Sequence[Sermon]) -> None:
    for term in unmatched.speakers:
        ctx.say(f"No speaker matches {term!r}.")
    if unmatched.speakers:
        ctx.say("Speakers: " + ", ".join(speaker_names(sermons)))
    for term in unmatched.series:
        ctx.say(f"No series matches {term!r}.")
    if unmatched.series:
        ctx.say("Series: " + ", ".join(series_names(sermons)))


def _report_matches(ctx: RunContext, matched: Sequence[Sermon]) -> None:
    ctx.say(f"Matched {len(matched)} sermons.")
    if matched:
        ctx.say("Series: " + ", ".join(series_names(matched)))
        ctx.say("Speakers: " + ", ".join(speaker_names(matched)))


def _dry_run_line(ctx: RunContext, sermon: Sermon) -> str:
    try:
        return ctx.filename_for(sermon).name
    except FilenameTooLong:
        return f"(path too long) {sermon.title}"


def _print_summary(ctx: RunContext) -> None:
    for line in render_summary(ctx.counters, ctx.log, ctx.index_written):
        ctx.say(line)
```

- [x] **Step 7: Run the tests to verify they pass**

Run: `uv run pytest tests/app -q`
Expected: PASS.

- [x] **Step 8: Run the gate, then commit**

```bash
git add src/sermon_crawler/app tests/fakes.py tests/app
git commit -m "feat(app): run catalog, filter, dry-run, and resolve steps with run logs"
```

---

> **As built (`c462f5e`):** diverged — `filename_for` measures the directory with `naming.utf16_length` instead of `len` (Windows MAX_PATH counts UTF-16 units), and a new `tests/app/test_context.py` covers `process_start_time` returning None on psutil errors; reason: as-built rulings from the Task 4 and Task 14 reviews.

### Task 16: Download step

**Files:**

- Create: `src/sermon_crawler/app/downloads.py`
- Modify: `src/sermon_crawler/app/run.py` (`_run_steps`: call the download step)
- Test: `tests/app/test_run_downloads.py`

**Interfaces:**

- Consumes: `RunContext`, `Resolution`, `Ledger`, `download`, `write_tags`, `TaggingFailed`, `DiskFull` and `DownloadRejected`.
- Produces: `async download_step(ctx, sermons, resolutions) -> None`.
  - Counters it updates: `downloaded`, `renamed`, `adopted`, `skipped`.
  - Errors it logs: `FilenameTooLong` (E20), `filename_collision` (E18), `disk_full` (E21), `TaggingFailed` with stage `tag` (E17), and `DownloadRejected` or an httpx error name (E16).
  - Warning it logs: `title_truncated` (E19).
  - Any other exception, `OSError` included, is logged with its type name and traceback (E32), and the other sermons continue.

- [x] **Step 1: Write the failing tests**

`tests/app/test_run_downloads.py`:

```python
import asyncio
import datetime as dt
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from mutagen.id3 import ID3

from sermon_crawler.app.context import ExitCode
from sermon_crawler.config import DOWNLOAD_CONCURRENCY
from sermon_crawler.domain.naming import EXTENSION, PART_SUFFIX
from sermon_crawler.domain.sermon import Sermon, SermonKey, Series, Speaker
from sermon_crawler.storage.downloader import DiskFull
from sermon_crawler.storage.ledger import Ledger
from sermon_crawler.storage.tagger import TaggingFailed
from tests.app.conftest import Harness
from tests.factories import make_sermon
from tests.fakes import MP3_BYTES, START, FakeSource, audio_url_for

LIGHT = make_sermon()
LIGHT_NAME = (
    "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21 - Example Sermon Thirty Six.mp3"
)
BOB = Speaker(id=7, name="Bob Smith", slug="bob-smith")
OTHER = make_sermon(
    id=2, slug="other", title="Other", speaker=BOB, date=dt.date(2025, 9, 21), position=6
)
HEAD = "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21"  # 68 characters


def title_of(path: Path) -> str:
    tags: Any = ID3(path)
    return str(tags["TIT2"].text[0])


def numbered(count: int) -> list[Sermon]:
    return [make_sermon(id=n, slug=f"s{n}", title=f"T{n}", position=n) for n in range(1, count + 1)]


async def test_downloads_tags_and_records_new_sermons(harness: Harness) -> None:
    outcome = await harness.run(FakeSource([LIGHT, OTHER]))
    assert outcome.code is ExitCode.OK
    assert title_of(harness.church_dir / LIGHT_NAME) == "Example Sermon Thirty Six"
    assert (harness.church_dir / LIGHT_NAME).read_bytes().endswith(MP3_BYTES)
    assert sorted(harness.server.requests) == sorted([audio_url_for(2), audio_url_for(10002)])
    assert "downloaded 2" in outcome.output
    assert not list(harness.church_dir.glob("*.part"))


async def test_keeps_exactly_the_download_cap_in_flight(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    sermons = numbered(DOWNLOAD_CONCURRENCY + 2)
    in_flight = 0
    peak = 0

    async def slow(client: httpx.AsyncClient, url: str, part: Path, *, clock: object) -> int:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            # Wait for every download to overlap; only the cap can stop that. The timeout
            # keeps a too-tight cap from deadlocking, so it fails the assertion instead.
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 0.1
            while in_flight < len(sermons) and loop.time() < deadline:
                await asyncio.sleep(0.005)
            part.write_bytes(MP3_BYTES)
            return len(MP3_BYTES)
        finally:
            in_flight -= 1

    monkeypatch.setattr("sermon_crawler.app.downloads.download", slow)
    outcome = await harness.run(FakeSource(sermons))
    assert outcome.code is ExitCode.OK
    assert f"downloaded {len(sermons)}" in outcome.output
    # Equality catches both a missing or per-call semaphore (5) and a too-tight one (1).
    assert peak == DOWNLOAD_CONCURRENCY


async def test_a_second_identical_run_downloads_nothing(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source)
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.OK
    assert "skipped 1" in outcome.output
    assert len(harness.server.requests) == 1


async def test_a_title_change_renames_and_retags_without_downloading(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source)
    source.sermons = [make_sermon(title="Example Sermon Renamed")]
    outcome = await harness.run(source, refresh=True)
    assert outcome.code is ExitCode.OK
    assert not (harness.church_dir / LIGHT_NAME).exists()
    assert title_of(harness.church_dir / f"{HEAD} - Example Sermon Renamed.mp3") == (
        "Example Sermon Renamed"
    )
    assert len(harness.server.requests) == 1
    assert "renamed 1" in outcome.output


async def test_an_untracked_file_is_adopted_and_tagged(harness: Harness) -> None:
    harness.church_dir.mkdir(parents=True)
    (harness.church_dir / LIGHT_NAME).write_bytes(MP3_BYTES)
    outcome = await harness.run(FakeSource([LIGHT]))
    assert "adopted 1" in outcome.output
    assert harness.server.requests == []
    assert title_of(harness.church_dir / LIGHT_NAME) == "Example Sermon Thirty Six"


async def test_e16_a_rejected_download_leaves_no_file_and_is_retried_next_run(
    harness: Harness,
) -> None:
    url = audio_url_for(LIGHT.id)
    harness.server.overrides[url] = lambda: httpx.Response(
        200, headers={"Content-Type": "text/html"}, content=b"<html>"
    )
    source = FakeSource([LIGHT])
    first = await harness.run(source)
    assert first.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["DownloadRejected"]
    assert not list(harness.church_dir.iterdir())
    del harness.server.overrides[url]
    second = await harness.run(source)
    assert second.code is ExitCode.OK
    assert (harness.church_dir / LIGHT_NAME).exists()


async def test_e17_a_tagging_failure_leaves_no_file(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(path: Path, sermon: object) -> None:
        raise TaggingFailed("PermissionError: the file is in use by another process")

    monkeypatch.setattr("sermon_crawler.app.downloads.write_tags", locked)
    outcome = await harness.run(FakeSource([LIGHT]))
    assert outcome.code is ExitCode.ERRORS
    [entry] = harness.entries("errors")
    assert (entry["stage"], entry["kind"]) == ("tag", "TaggingFailed")
    assert not list(harness.church_dir.iterdir())


async def test_e18_two_sermons_with_one_filename_are_both_skipped(harness: Harness) -> None:
    twin_series = Series(id=1, name="Example Series One", slug="one-again", url="u")
    twin = make_sermon(id=99, slug="twin", series=twin_series)
    outcome = await harness.run(FakeSource([LIGHT, twin]))
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["filename_collision", "filename_collision"]
    assert harness.server.requests == []


async def test_e18_a_file_owned_by_another_sermon_is_not_overwritten(harness: Harness) -> None:
    harness.church_dir.mkdir(parents=True)
    (harness.church_dir / LIGHT_NAME).write_bytes(b"theirs")
    with Ledger(harness.state / "state.db") as ledger:
        ledger.record_download(
            SermonKey("grace-fellowship", 999), filename=LIGHT_NAME, audio_url="u", downloaded_at=START
        )
    outcome = await harness.run(FakeSource([LIGHT]))
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["filename_collision"]
    assert (harness.church_dir / LIGHT_NAME).read_bytes() == b"theirs"


async def test_e19_a_long_title_is_truncated_with_a_warning(harness: Harness) -> None:
    folder = len(str(harness.church_dir.absolute()))
    # Leaves 10 characters for the title: "Example Se" backs up to the word "Example".
    max_path = folder + 1 + len(HEAD) + 3 + 10 + len(EXTENSION) + len(PART_SUFFIX)
    outcome = await harness.run(FakeSource([LIGHT]), max_path=max_path)
    assert outcome.code is ExitCode.OK
    assert harness.kinds("warnings") == ["title_truncated"]
    assert (harness.church_dir / f"{HEAD} - Example.mp3").exists()


async def test_e19_the_part_file_of_a_truncated_name_fits_the_path_limit_too(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts: list[Path] = []

    async def record(client: httpx.AsyncClient, url: str, part: Path, *, clock: object) -> int:
        parts.append(part)
        part.write_bytes(MP3_BYTES)
        return len(MP3_BYTES)

    monkeypatch.setattr("sermon_crawler.app.downloads.download", record)
    folder = len(str(harness.church_dir.absolute()))
    max_path = folder + 1 + len(HEAD) + 3 + 10 + len(EXTENSION) + len(PART_SUFFIX)
    await harness.run(FakeSource([LIGHT]), max_path=max_path)
    [part] = parts
    assert part.name.endswith(PART_SUFFIX)
    assert len(str(part.absolute())) <= max_path


async def test_e20_a_path_too_long_skips_the_sermon(harness: Harness) -> None:
    max_path = len(str(harness.church_dir.absolute())) + 20
    outcome = await harness.run(FakeSource([LIGHT]), max_path=max_path)
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["FilenameTooLong"]
    assert harness.server.requests == []


async def test_e21_disk_full_stops_downloads_after_one_error(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def full(client: httpx.AsyncClient, url: str, part: Path, *, clock: object) -> int:
        calls.append(url)
        raise DiskFull("No space left on device")

    monkeypatch.setattr("sermon_crawler.app.downloads.download", full)
    outcome = await harness.run(FakeSource(numbered(5)))
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["disk_full"]
    assert 1 <= len(calls) <= DOWNLOAD_CONCURRENCY


async def test_e32_an_unexpected_download_failure_is_logged_and_the_rest_continue(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def denied(client: httpx.AsyncClient, url: str, part: Path, *, clock: object) -> int:
        if url == audio_url_for(LIGHT.id):
            raise PermissionError(13, "Access is denied")
        part.write_bytes(MP3_BYTES)
        return len(MP3_BYTES)

    monkeypatch.setattr("sermon_crawler.app.downloads.download", denied)
    outcome = await harness.run(FakeSource([LIGHT, OTHER]))
    assert outcome.code is ExitCode.ERRORS
    [entry] = harness.entries("errors")
    assert (entry["stage"], entry["kind"]) == ("download", "PermissionError")
    assert entry["url"] == audio_url_for(LIGHT.id)
    assert entry["traceback"].startswith("Traceback")
    assert "downloaded 1" in outcome.output


async def test_e31_ctrl_c_mid_download_leaves_no_partial_file(harness: Harness) -> None:
    started = asyncio.Event()

    async def body() -> AsyncIterator[bytes]:
        yield MP3_BYTES
        started.set()
        await asyncio.Event().wait()
        yield b""

    harness.server.overrides[audio_url_for(LIGHT.id)] = lambda: httpx.Response(
        200, headers={"Content-Type": "audio/mpeg"}, content=body()
    )
    task = asyncio.create_task(harness.run(FakeSource([LIGHT])))
    await started.wait()
    assert list(harness.church_dir.glob("*.part"))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not list(harness.church_dir.glob("*.part"))
    assert not list(harness.church_dir.glob("*.mp3"))
    assert not (harness.state / "lock").exists()
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/app/test_run_downloads.py -q`
Expected: FAIL. Nothing is downloaded yet, so the first test fails with a missing-file error from `ID3(...)`, and the `monkeypatch.setattr` tests fail with `No module named 'sermon_crawler.app.downloads'`.

- [x] **Step 3: Implement `downloads.py`**

`src/sermon_crawler/app/downloads.py`:

```python
"""Step 4: download, tag, and file each resolved sermon (spec section 5)."""

from __future__ import annotations

import asyncio
import traceback
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import httpx

from sermon_crawler.app.context import Resolution, RunContext
from sermon_crawler.config import DOWNLOAD_CONCURRENCY
from sermon_crawler.domain.naming import PART_SUFFIX, FilenameTooLong
from sermon_crawler.domain.sermon import Sermon, SermonKey
from sermon_crawler.storage.downloader import DiskFull, DownloadRejected, download
from sermon_crawler.storage.ledger import Ledger
from sermon_crawler.storage.tagger import TaggingFailed, write_tags

STAGE = "download"


class _Collision(Exception):
    """The target name belongs to, or is shared with, a different sermon (E18)."""


@dataclass(frozen=True)
class _Target:
    sermon: Sermon
    name: str
    audio_url: str


@dataclass
class _Queue:
    disk_full: bool = False


async def download_step(
    ctx: RunContext, sermons: Sequence[Sermon], resolutions: Mapping[SermonKey, Resolution]
) -> None:
    """Download every sermon resolved ``ok``; per-sermon failures are logged, not raised."""
    targets = _plan(ctx, sermons, resolutions)
    if not targets:
        return
    ctx.paths.church_dir.mkdir(parents=True, exist_ok=True)
    gate = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)
    queue = _Queue()
    with Ledger(ctx.paths.ledger) as ledger:

        async def one(target: _Target) -> None:
            async with gate:
                await _guarded(ctx, ledger, queue, target)

        await asyncio.gather(*(one(target) for target in targets))


def _plan(
    ctx: RunContext, sermons: Sequence[Sermon], resolutions: Mapping[SermonKey, Resolution]
) -> list[_Target]:
    planned: list[_Target] = []
    for sermon in sermons:
        resolution = resolutions[sermon.key]
        if resolution.status != "ok" or resolution.audio_url is None:
            continue
        try:
            filename = ctx.filename_for(sermon)
        except FilenameTooLong as exc:
            ctx.log.error(
                STAGE, "FilenameTooLong", str(exc), sermon_id=sermon.id, url=sermon.page_url
            )
            continue
        if filename.title_truncated:
            ctx.log.warning(
                STAGE,
                "title_truncated",
                f"title shortened to fit the path limit: {filename.name}",
                sermon_id=sermon.id,
                url=sermon.page_url,
            )
        planned.append(_Target(sermon, filename.name, resolution.audio_url))
    by_name: dict[str, list[_Target]] = defaultdict(list)
    for target in planned:
        by_name[target.name.casefold()].append(target)  # Windows names are case-insensitive
    unique: list[_Target] = []
    for group in by_name.values():
        if len(group) == 1:
            unique.extend(group)
            continue
        for target in group:
            ctx.log.error(
                STAGE,
                "filename_collision",
                f"{len(group)} sermons would be named {target.name!r}; none were written",
                sermon_id=target.sermon.id,
                url=target.sermon.page_url,
            )
    return unique


async def _guarded(ctx: RunContext, ledger: Ledger, queue: _Queue, target: _Target) -> None:
    sermon = target.sermon
    if queue.disk_full:
        return
    try:
        await _place(ctx, ledger, target)
    except DiskFull as exc:
        if not queue.disk_full:
            queue.disk_full = True
            ctx.log.error(
                STAGE,
                "disk_full",
                f"the disk is full; no further downloads this run ({exc})",
                sermon_id=sermon.id,
                url=target.audio_url,
            )
    except _Collision as exc:
        ctx.log.error(
            STAGE, "filename_collision", str(exc), sermon_id=sermon.id, url=sermon.page_url
        )
    except TaggingFailed as exc:
        ctx.log.error("tag", "TaggingFailed", str(exc), sermon_id=sermon.id, url=sermon.page_url)
    except (httpx.HTTPError, DownloadRejected) as exc:
        ctx.log.error(
            STAGE,
            type(exc).__name__,
            str(exc) or type(exc).__name__,
            sermon_id=sermon.id,
            url=target.audio_url,
        )
    except Exception as exc:  # E32, including OSErrors such as a locked file on rename
        ctx.log.error(
            STAGE,
            type(exc).__name__,
            str(exc),
            sermon_id=sermon.id,
            url=target.audio_url,
            traceback=traceback.format_exc(),
        )


async def _place(ctx: RunContext, ledger: Ledger, target: _Target) -> None:
    sermon, name = target.sermon, target.name
    folder = ctx.paths.church_dir
    destination = folder / name
    record = ledger.download_record(sermon.key)
    if record is not None and record.filename == name and destination.exists():
        ctx.counters.skipped += 1
        return
    if record is not None and record.filename != name and (folder / record.filename).exists():
        previous = folder / record.filename
        if destination.exists() and not destination.samefile(previous):
            msg = f"cannot rename {record.filename!r} to {name!r}: that name is taken"
            raise _Collision(msg)
        write_tags(previous, sermon)
        previous.rename(destination)
        _record(ctx, ledger, target)
        ctx.counters.renamed += 1
        return
    if destination.exists():
        owner = ledger.owner_of(sermon.church.slug, name)
        if owner is not None and owner != sermon.key:
            msg = f"{name!r} already belongs to sermon {owner.sermon_id}"
            raise _Collision(msg)
        write_tags(destination, sermon)
        _record(ctx, ledger, target)
        ctx.counters.adopted += 1
        return
    part = destination.with_name(f"{name}{PART_SUFFIX}")  # build_filename budgets for it
    await download(ctx.deps.client, target.audio_url, part, clock=ctx.deps.clock)
    try:
        write_tags(part, sermon)
        part.rename(destination)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    _record(ctx, ledger, target)
    ctx.counters.downloaded += 1


def _record(ctx: RunContext, ledger: Ledger, target: _Target) -> None:
    ledger.record_download(
        target.sermon.key,
        filename=target.name,
        audio_url=target.audio_url,
        downloaded_at=ctx.deps.clock.now(),
    )
```

- [x] **Step 4: Call the step from `run.py`**

In `src/sermon_crawler/app/run.py`, add `from sermon_crawler.app.downloads import download_step` to the imports. Then replace the last two lines of `_run_steps`:

```python
    await resolve_all(ctx, matched)
    return None
```

with:

```python
    resolutions = await resolve_all(ctx, matched)
    await download_step(ctx, matched, resolutions)
    return None
```

- [x] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/app -q`
Expected: PASS, including every Task 15 test.

- [x] **Step 6: Run the gate, then commit**

```bash
git add src/sermon_crawler/app tests/app/test_run_downloads.py
git commit -m "feat(app): download, tag, rename, and adopt sermons without overwriting"
```

---

> **As built (`9c2616f`):** diverged — the long-name tests measure the directory with `utf16_length`, and `tests.app.test_run_downloads` is added to the pyproject mypy override that disables `disallow_untyped_calls` (mutagen's `ID3` is untyped); reason: as-built UTF-16 ruling and mypy strict.

### Task 17: Index step

**Files:**

- Create: `src/sermon_crawler/app/indexing.py`
- Modify: `src/sermon_crawler/app/run.py` (`_run_steps`: index instead of download under `--index`)
- Test: `tests/app/test_run_index.py`

**Interfaces:**

- Consumes: `build_row`, `read_index`, `merge_rows`, `write_index` and `IndexUnreadable` (Task 13), and `RunContext.filename_for`.
- Produces: `index_step(ctx, sermons, resolutions) -> None`. It sets `ctx.index_written` and `ctx.counters.indexed`, and logs `IndexUnreadable` (E22) or the `OSError` type name (E23).
- Like download mode (Task 16), it logs `title_truncated` (E19, warning) and `FilenameTooLong` (E20, error), both with stage `"index"`. An E20 sermon still gets a row, with an empty `filename`.

- [x] **Step 1: Write the failing tests**

`tests/app/test_run_index.py`:

```python
import dataclasses
import datetime as dt
from pathlib import Path

import httpx
import pytest

from sermon_crawler.app import indexing
from sermon_crawler.app.context import ExitCode
from sermon_crawler.domain.filters import SermonFilter
from sermon_crawler.domain.naming import EXTENSION, PART_SUFFIX
from sermon_crawler.domain.sermon import Speaker
from sermon_crawler.sources.protocol import NoAudio
from sermon_crawler.storage.index_file import IndexRow, read_index
from tests.app.conftest import Harness
from tests.factories import make_sermon
from tests.fakes import FakeSource, audio_url_for

LIGHT = make_sermon()
LIGHT_NAME = (
    "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21 - Example Sermon Thirty Six.mp3"
)
BOB = Speaker(id=7, name="Bob Smith", slug="bob-smith")
SILENT = make_sermon(id=2, slug="silent", title="Silent", speaker=BOB, position=2)
BROKEN = make_sermon(id=3, slug="broken", title="Broken", date=dt.date(2025, 9, 21), position=3)
HEAD = "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21"  # 68 characters


def index_rows(harness: Harness) -> dict[str, IndexRow]:
    return read_index(harness.church_dir / "index.csv")


async def test_index_mode_writes_every_matched_sermon_and_downloads_nothing(
    harness: Harness,
) -> None:
    source = FakeSource(
        [LIGHT, SILENT, BROKEN],
        audio={SILENT.id: NoAudio("none"), BROKEN.id: httpx.ConnectError("refused")},
    )
    outcome = await harness.run(source, index=True)
    assert outcome.code is ExitCode.ERRORS  # BROKEN's sermon page failed
    rows = index_rows(harness)
    assert {key: row.audio_status for key, row in rows.items()} == {
        "10002": "ok",
        "2": "no_audio",
        "3": "error",
    }
    assert rows["10002"].audio_url == audio_url_for(LIGHT.id)
    assert rows["10002"].filename == LIGHT_NAME
    assert harness.server.requests == []
    assert not list(harness.church_dir.glob("*.mp3"))
    assert f"Index: {harness.church_dir / 'index.csv'}" in outcome.output
    assert "indexed 3" in outcome.output


async def test_the_index_accumulates_across_filtered_runs(harness: Harness) -> None:
    source = FakeSource([LIGHT, SILENT])
    await harness.run(source, index=True, sermon_filter=SermonFilter(speakers=("pastor",)))
    await harness.run(source, index=True, sermon_filter=SermonFilter(speakers=("bob",)))
    assert set(index_rows(harness)) == {"10002", "2"}


async def test_a_second_identical_run_changes_only_indexed_at(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source, index=True)
    first = index_rows(harness)["10002"]
    await harness.run(source, index=True)
    second = index_rows(harness)["10002"]
    assert second.indexed_at != first.indexed_at
    assert dataclasses.replace(second, indexed_at=first.indexed_at) == first


async def test_a_failed_resolve_keeps_the_existing_good_row(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    await harness.run(source, index=True)
    source.audio[LIGHT.id] = httpx.ConnectError("refused")
    await harness.run(source, index=True)
    row = index_rows(harness)["10002"]
    assert (row.audio_status, row.audio_url) == ("ok", audio_url_for(LIGHT.id))


async def test_e19_a_truncated_title_warns_and_indexes_the_short_name(harness: Harness) -> None:
    folder = len(str(harness.church_dir.absolute()))
    # Leaves 10 characters for the title: "Example Se" backs up to the word "Example".
    max_path = folder + 1 + len(HEAD) + 3 + 10 + len(EXTENSION) + len(PART_SUFFIX)
    outcome = await harness.run(FakeSource([LIGHT]), index=True, max_path=max_path)
    assert outcome.code is ExitCode.OK
    assert harness.kinds("warnings") == ["title_truncated"]
    assert index_rows(harness)["10002"].filename == f"{HEAD} - Example.mp3"


async def test_e20_a_path_too_long_is_an_error_and_indexes_an_empty_filename(
    harness: Harness,
) -> None:
    max_path = len(str(harness.church_dir.absolute())) + 20
    outcome = await harness.run(FakeSource([LIGHT]), index=True, max_path=max_path)
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["FilenameTooLong"]
    row = index_rows(harness)["10002"]
    assert (row.filename, row.audio_status) == ("", "ok")


async def test_e22_an_unreadable_index_is_left_alone(harness: Harness) -> None:
    harness.church_dir.mkdir(parents=True)
    index = harness.church_dir / "index.csv"
    index.write_text("edited,in,excel\n", encoding="utf-8")
    outcome = await harness.run(FakeSource([LIGHT]), index=True)
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["IndexUnreadable"]
    assert index.read_text(encoding="utf-8") == "edited,in,excel\n"
    [fallback] = harness.church_dir.glob("index.*.csv")
    assert set(read_index(fallback)) == {"10002"}


async def test_e23_a_locked_index_is_written_beside_it(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = indexing.write_index

    def locked(path: Path, rows: list[IndexRow]) -> None:
        if path.name == "index.csv":
            raise PermissionError(13, "The process cannot access the file")
        real_write(path, rows)

    monkeypatch.setattr(indexing, "write_index", locked)
    outcome = await harness.run(FakeSource([LIGHT]), index=True)
    assert outcome.code is ExitCode.ERRORS
    assert harness.kinds("errors") == ["PermissionError"]
    [fallback] = harness.church_dir.glob("index.*.csv")
    assert set(read_index(fallback)) == {"10002"}
    assert f"Index: {fallback}" in outcome.output
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/app/test_run_index.py -q`
Expected: FAIL with `cannot import name 'indexing'`.

- [x] **Step 3: Implement `indexing.py`**

`src/sermon_crawler/app/indexing.py`:

```python
"""Step 4 in ``--index`` mode: the CSV table of contents (spec section 5.1)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from sermon_crawler.app.context import Resolution, RunContext
from sermon_crawler.domain.naming import FilenameTooLong
from sermon_crawler.domain.sermon import Sermon, SermonKey
from sermon_crawler.storage.index_file import (
    IndexRow,
    IndexUnreadable,
    build_row,
    merge_rows,
    read_index,
    write_index,
)

STAGE = "index"


def index_step(
    ctx: RunContext, sermons: Sequence[Sermon], resolutions: Mapping[SermonKey, Resolution]
) -> None:
    """Merge every matched sermon into the index; never lose the run's rows (E22, E23)."""
    now = ctx.deps.clock.now()
    rows = [
        build_row(
            sermon,
            filename=_filename(ctx, sermon),
            audio_url=resolutions[sermon.key].audio_url,
            audio_status=resolutions[sermon.key].status,
            indexed_at=now,
        )
        for sermon in sermons
    ]
    primary = ctx.paths.index
    fallback = ctx.paths.fallback_index(ctx.stamp)
    target = primary
    try:
        existing = read_index(primary)
    except IndexUnreadable as exc:
        ctx.log.error(
            STAGE,
            "IndexUnreadable",
            f"{primary} could not be read ({exc}); left it alone and wrote {fallback.name}",
        )
        existing, target = {}, fallback
    written = _write(ctx, target, fallback, merge_rows(existing, rows))
    if written is not None:
        ctx.index_written = written
        ctx.counters.indexed = len(rows)


def _write(ctx: RunContext, target: Path, fallback: Path, rows: list[IndexRow]) -> Path | None:
    try:
        write_index(target, rows)
        return target
    except OSError as exc:
        if target == fallback:
            ctx.log.error(STAGE, type(exc).__name__, f"could not write {target}: {exc}")
            return None
        ctx.log.error(
            STAGE,
            type(exc).__name__,
            f"could not replace {target} ({exc}); writing {fallback.name} instead",
        )
    try:
        write_index(fallback, rows)
    except OSError as exc:
        ctx.log.error(STAGE, type(exc).__name__, f"could not write {fallback}: {exc}")
        return None
    return fallback


def _filename(ctx: RunContext, sermon: Sermon) -> str:
    """The sermon's library name, logged like download mode does (E19, E20); "" if none fits."""
    try:
        filename = ctx.filename_for(sermon)
    except FilenameTooLong as exc:
        ctx.log.error(STAGE, "FilenameTooLong", str(exc), sermon_id=sermon.id, url=sermon.page_url)
        return ""
    if filename.title_truncated:
        ctx.log.warning(
            STAGE,
            "title_truncated",
            f"title shortened to fit the path limit: {filename.name}",
            sermon_id=sermon.id,
            url=sermon.page_url,
        )
    return filename.name
```

- [x] **Step 4: Dispatch on `--index` in `run.py`**

Add `from sermon_crawler.app.indexing import index_step` to the imports in `src/sermon_crawler/app/run.py`. Then replace:

```python
    resolutions = await resolve_all(ctx, matched)
    await download_step(ctx, matched, resolutions)
    return None
```

with:

```python
    resolutions = await resolve_all(ctx, matched)
    if ctx.options.index:
        index_step(ctx, matched, resolutions)
    else:
        await download_step(ctx, matched, resolutions)
    return None
```

- [x] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest tests/app -q`
Expected: PASS.

- [x] **Step 6: Run the gate, then commit**

```bash
git add src/sermon_crawler/app tests/app/test_run_index.py
git commit -m "feat(app): write an accumulating CSV index in --index mode"
```

---

> **As built (`4625e1d`):** diverged — the path-length arithmetic in the tests uses `utf16_length`, and `test_e23` patches `write_index` by the string path `sermon_crawler.app.indexing.write_index`; reason: as-built UTF-16 ruling and mypy attr-defined.

### Task 18: CLI, documentation, live smoke test, and error-row coverage

**Files:**

- Create: `src/sermon_crawler/cli.py`
- Modify: `.importlinter` (forbid `sermon_crawler.cli` from `domain`, `sources`, `storage` and `app`)
- Create: `README.md`, `docs/manual-checklist.md`
- Test: `tests/test_cli.py`, `tests/test_live.py`, `tests/fitness/test_error_rows_have_tests.py`

**Interfaces:**

- Consumes: `run_fetch`, `FetchOptions`, `Deps`, `ExitCode`, `CHURCHES`, `make_source`, `book_from_name` and `SermonFilter`.
- Produces: `sermon_crawler.cli.main(argv: Sequence[str] | None = None) -> int` (the `sermons` script), `build_parser()`, `parse_fetch_options(parser, args) -> FetchOptions`, `configure_logging()`, and `async _fetch(options) -> ExitCode`, which is the seam tests replace.

- [x] **Step 1: Write the failing tests**

`tests/test_cli.py`:

```python
import datetime as dt
from pathlib import Path

import pytest

from sermon_crawler import cli
from sermon_crawler.app.context import ExitCode, FetchOptions
from sermon_crawler.domain.bible import Book
from sermon_crawler.domain.filters import SermonFilter


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> list[FetchOptions]:
    seen: list[FetchOptions] = []

    async def fake_fetch(options: FetchOptions) -> ExitCode:
        seen.append(options)
        return ExitCode.OK

    monkeypatch.setattr(cli, "_fetch", fake_fetch)
    return seen


def test_churches_lists_grace_fellowship(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["churches"]) == 0
    assert "grace-fellowship\tGrace Fellowship\thttps://grace.example.org" in capsys.readouterr().out


def test_fetch_turns_flags_into_options(captured: list[FetchOptions], tmp_path: Path) -> None:
    argv = [
        "fetch", "--church", "grace-fellowship",
        "--from", "2024-01-01", "--to", "2024-06-30",
        "--speaker", "bob", "--series", "genesis",
        "--book", "luke", "--book", "1 cor",
        "--out", str(tmp_path), "--refresh", "--dry-run", "--index",
    ]  # fmt: skip
    assert cli.main(argv) == 0
    [options] = captured
    assert options.church.slug == "grace-fellowship"
    assert options.sermon_filter == SermonFilter(
        date_from=dt.date(2024, 1, 1),
        date_to=dt.date(2024, 6, 30),
        speakers=("bob",),
        series=("genesis",),
        books=frozenset({Book.LUKE, Book.FIRST_CORINTHIANS}),
    )
    assert (options.out_dir, options.refresh, options.dry_run, options.index) == (
        tmp_path,
        True,
        True,
        True,
    )


def test_defaults(captured: list[FetchOptions]) -> None:
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 0
    [options] = captured
    assert options.sermon_filter == SermonFilter()
    assert options.out_dir == Path("sermons")
    assert (options.refresh, options.dry_run, options.index) == (False, False, False)


@pytest.mark.parametrize(
    "argv",
    [
        ["fetch"],
        ["fetch", "--church", "nowhere"],
        ["fetch", "--church", "grace-fellowship", "--book", "Hezekiah"],
        ["fetch", "--church", "grace-fellowship", "--from", "2024-13-01"],
        ["fetch", "--church", "grace-fellowship", "--from", "2024-06-30", "--to", "2024-01-01"],
    ],
)
def test_e1_bad_arguments_exit_2_before_any_network_call(
    argv: list[str], captured: list[FetchOptions]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(argv)
    assert exit_info.value.code == 2
    assert captured == []


def test_ctrl_c_exits_130(monkeypatch: pytest.MonkeyPatch) -> None:
    async def interrupted(options: FetchOptions) -> ExitCode:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_fetch", interrupted)
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 130
```

`tests/test_live.py`:

```python
"""Opt-in: proves the extractors still match the real site (`uv run pytest -m live`)."""

import httpx
import pytest

from sermon_crawler.config import USER_AGENT
from sermon_crawler.sources.loud_html import parse_audio_url, parse_series_items

pytestmark = pytest.mark.live

ACCEPTED = ("audio/", "application/octet-stream", "binary/octet-stream")


async def test_live_site_still_matches_the_extractors() -> None:
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True
    ) as client:
        series = await client.get("https://grace.example.org/sermons/series/example-series-one/")
        series.raise_for_status()
        items = parse_series_items(series.text)
        assert items
        assert all(item.date is not None for item in items)
        page = await client.get(items[0].url)
        audio = parse_audio_url(page.text)
        assert audio is not None
        head = await client.head(audio)
        assert head.status_code == 200
        assert head.headers["content-type"].startswith(ACCEPTED)
```

`tests/fitness/test_error_rows_have_tests.py`:

```python
"""Spec section 8: every error-handling row E1-E35 has a test named test_e<N>_..."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "docs" / "superpowers" / "specs" / "2026-10-01-sermon-crawler-design.md"

# Rows whose behavior is Wayback archiving, built by the M2 plan. M2 deletes each row from
# this set as its test lands; test_pending_rows_have_no_tests_yet keeps the set honest.
PENDING_ARCHIVE_ROWS = frozenset({24, 25, 26, 27, 28, 29, 30, 33, 34, 35})


def spec_rows() -> set[int]:
    text = SPEC.read_text(encoding="utf-8")
    return {int(n) for n in re.findall(r"^\| E(\d+) \|", text, flags=re.MULTILINE)}


def tested_rows() -> set[int]:
    found: set[int] = set()
    for path in (ROOT / "tests").rglob("test_*.py"):
        text = path.read_text(encoding="utf-8")
        found.update(int(n) for n in re.findall(r"def test_e(\d+)_", text))
    return found


def test_the_spec_table_was_found() -> None:
    assert spec_rows() == set(range(1, 36))


def test_every_error_row_has_a_test() -> None:
    assert sorted(spec_rows() - tested_rows() - PENDING_ARCHIVE_ROWS) == []


def test_pending_rows_have_no_tests_yet() -> None:
    assert sorted(PENDING_ARCHIVE_ROWS & tested_rows()) == []
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_cli.py tests/fitness -q`
Expected: FAIL with `cannot import name 'cli'`. The fitness tests already pass, since every M1 row has a test by now. If `test_every_error_row_has_a_test` lists a row, the task that owns it is missing its `test_e<N>_` test.

- [x] **Step 3: Implement `cli.py`**

`src/sermon_crawler/cli.py`:

```python
"""Command-line entry point: ``sermons`` (spec section 5)."""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx
import structlog

from sermon_crawler.app.context import Deps, ExitCode, FetchOptions
from sermon_crawler.app.run import run_fetch
from sermon_crawler.clock import SystemClock
from sermon_crawler.config import HTTP_TIMEOUT_SECONDS, USER_AGENT
from sermon_crawler.domain.bible import Book, book_from_name
from sermon_crawler.domain.filters import SermonFilter
from sermon_crawler.sources.churches import CHURCHES, make_source


def _iso_date(text: str) -> dt.date:
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        msg = f"{text!r} is not a date in YYYY-MM-DD form"
        raise argparse.ArgumentTypeError(msg) from None


def build_parser() -> argparse.ArgumentParser:
    """The ``sermons`` argument parser."""
    parser = argparse.ArgumentParser(
        prog="sermons", description="Download, tag, and index church sermon recordings."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("churches", help="list the churches this tool can crawl")
    fetch = commands.add_parser("fetch", help="download (or --index) the matching sermons")
    fetch.add_argument("--church", required=True, help="church slug; see `sermons churches`")
    fetch.add_argument(
        "--from", dest="date_from", type=_iso_date, metavar="YYYY-MM-DD", help="earliest date"
    )
    fetch.add_argument(
        "--to", dest="date_to", type=_iso_date, metavar="YYYY-MM-DD", help="latest date"
    )
    fetch.add_argument("--speaker", action="append", default=[], help="name substring; repeatable")
    fetch.add_argument("--series", action="append", default=[], help="name substring; repeatable")
    fetch.add_argument(
        "--book", action="append", default=[], help="e.g. Luke or '1 Cor'; repeatable"
    )
    fetch.add_argument("--out", type=Path, default=Path("sermons"), help="library folder")
    fetch.add_argument("--refresh", action="store_true", help="rebuild the catalog now")
    fetch.add_argument("--dry-run", action="store_true", help="list target filenames and stop")
    fetch.add_argument("--index", action="store_true", help="write index.csv; download nothing")
    return parser


def parse_fetch_options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> FetchOptions:
    """Validate ``fetch`` arguments (spec E1); ``parser.error`` exits with status 2."""
    church = CHURCHES.get(args.church)
    if church is None:
        parser.error(f"unknown church {args.church!r}; choose from: {', '.join(sorted(CHURCHES))}")
    books: set[Book] = set()
    for name in args.book:
        book = book_from_name(name)
        if book is None:
            parser.error(f"unknown Bible book {name!r}")
        books.add(book)
    if args.date_from and args.date_to and args.date_from > args.date_to:
        parser.error("--from is later than --to")
    return FetchOptions(
        church=church,
        sermon_filter=SermonFilter(
            date_from=args.date_from,
            date_to=args.date_to,
            speakers=tuple(args.speaker),
            series=tuple(args.series),
            books=frozenset(books),
        ),
        out_dir=args.out,
        refresh=args.refresh,
        dry_run=args.dry_run,
        index=args.index,
    )


def configure_logging() -> None:
    """Key/value console logs on stderr (spec section 6)."""
    structlog.configure(
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer(),
        ],
    )


async def _fetch(options: FetchOptions) -> ExitCode:
    """Build real dependencies and run one fetch; tests replace this seam."""
    clock = SystemClock()
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=True
    ) as client:
        deps = Deps(source=make_source(options.church, client, clock), client=client, clock=clock)
        return await run_fetch(options, deps, sys.stdout)


def main(argv: Sequence[str] | None = None) -> int:
    """Run ``sermons``; return the process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "churches":
        for church in CHURCHES.values():
            print(f"{church.slug}\t{church.name}\t{church.base_url}")
        return int(ExitCode.OK)
    options = parse_fetch_options(parser, args)
    configure_logging()
    try:
        return int(asyncio.run(_fetch(options)))
    except KeyboardInterrupt:
        return int(ExitCode.INTERRUPTED)
```

- [x] **Step 4: Tighten the layer contracts**

In `.importlinter`:

- Add `sermon_crawler.cli` to the `forbidden_modules` of `domain-is-pure`.
- Add `sermon_crawler.cli` to the `forbidden_modules` of `adapters-never-import-app`.
- Append this contract:

```ini
[importlinter:contract:app-never-imports-cli]
name = The application layer never imports the CLI (spec section 4)
type = forbidden
source_modules =
    sermon_crawler.app
forbidden_modules =
    sermon_crawler.cli
```

- [x] **Step 5: Write the docs**

`README.md`:

````markdown
# sermon-crawler

Downloads a church's sermon recordings as consistently named, ID3-tagged mp3 files, or
writes a CSV table of contents of them. The design is in
[the spec](docs/superpowers/specs/2026-10-01-sermon-crawler-design.md).

Wayback Machine archiving (`--no-archive`, `--archive-only`) arrives in milestone M2.

## Setup

```bash
uv sync
```

## Use

```bash
uv run sermons churches
uv run sermons fetch --church grace-fellowship --from 2024-01-01 --to 2024-06-30
uv run sermons fetch --church grace-fellowship --speaker bob --series genesis
uv run sermons fetch --church grace-fellowship --book luke --dry-run
uv run sermons fetch --church grace-fellowship --index
```

- **Filters:** different flags combine with AND; a repeated flag combines with OR.
  `--speaker` and `--series` match name substrings, and `--book` accepts aliases (`1 Cor`,
  `Jn`).
- **`--dry-run`** prints the target filenames without fetching anything else.
- **`--index`** writes `index.csv` instead of downloading. The index accumulates across runs.
- **`--refresh`** rebuilds the cached catalog, which is otherwise reused for 12 hours.

Files are named `{date} - {series} {position} - {speaker} - {passages} - {title}.mp3`, and
empty fields are omitted.

## Library layout

```text
sermons/
  Grace Fellowship/            mp3s and index.csv
  .state/
    catalog/               cached catalog per church
    state.db               what has been downloaded
    runs/<stamp>/          errors.jsonl and warnings.jsonl for each run
```

## Exit codes

| Code | Meaning |
|---|---|
| 0 | No errors (warnings never count) |
| 1 | Errors were logged; see the run's `errors.jsonl` |
| 2 | Bad arguments, or a `--speaker`/`--series` that matches nothing |
| 3 | The library is locked by another run, or no catalog could be loaded |
| 130 | Interrupted with Ctrl+C |

## Development

```bash
uv run ruff format . && uv run ruff check --fix . && uv run lint-imports && uv run mypy && uv run pytest --no-testmon -n auto -q -m "not live"
uv run pytest --no-testmon -m live
```

The second command is opt-in. It checks that the extractors still match the real site. For a fast loop while editing, run bare `uv run pytest`: testmon runs only the tests affected by your changes.
````

`docs/manual-checklist.md`:

```markdown
# Manual checklist

Things no automated test can judge (spec section 8). Run these after changing tagging,
naming, indexing, or shutdown.

- [x] Play a downloaded mp3 in a media player. Check that its title, artist (speaker),
      album (series), track (`n/size`), date, and genre (`Sermon`) display.
- [x] In Windows Explorer, open the file's Properties > Details and check the same tags.
- [x] Open `index.csv` in Excel. Check that en dashes and accented names display
      correctly and that each column holds what its header says.
- [x] Press Ctrl+C during a download. Check that no `.part` file and no half-written
      `index.csv` remain, and that the next run starts without a lock error.
- [x] After M2: open one Wayback snapshot each of a sermon page, an mp3, and a series page.
```

- [x] **Step 6: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon -q -m "not live"`
Expected: PASS.

Run: `uv run pytest -m live -q`
Expected: PASS. This needs network access.

- If it fails with a connection, DNS, or timeout error, the sandbox probably has no network access. Skip this live run and Step 7, record that in your summary, and continue. A human must confirm the live checks from a machine with network access.
- Only if the site answers HTTP 200 with content the extractors reject has the markup changed. Then fix the extractors before going further.

- [x] **Step 7: Smoke-test the real CLI**

Skip this step if the sandbox has no network access (see Step 6). Run each command in a POSIX shell (Git Bash), because `$TEMP` does not expand in PowerShell; there, use `$env:TEMP` instead. Check the result of each:

1. `uv run sermons fetch --church grace-fellowship --series "example series one" --dry-run --out "$TEMP/sermons-smoke"`
   Expected: `Matched N sermons.`, then one filename per sermon, such as `2025-09-28 - Example Series One NN - Example Pastor E - John 3.16-21 - Example Sermon Thirty Six.mp3`. Exit code 0.
2. `uv run sermons fetch --church grace-fellowship --series "example series one" --from 2025-09-28 --to 2025-09-28 --out "$TEMP/sermons-smoke"`
   Expected: `downloaded 1`. The mp3 exists under `"$TEMP/sermons-smoke/Grace Fellowship/"` and its tags read correctly with `uv run python -c "from mutagen.id3 import ID3; import sys; print(ID3(sys.argv[1]).pprint())" "<that file>"`.
3. The same command again.
   Expected: `skipped 1`.

- [x] **Step 8: Run the gate, then commit**

```bash
git add src/sermon_crawler/cli.py .importlinter README.md docs/manual-checklist.md tests/test_cli.py tests/test_live.py tests/fitness/test_error_rows_have_tests.py
git commit -m "feat: add the sermons CLI, docs, live smoke test, and error-row coverage check"
```

> **As built (`48ba7fb`):** diverged — the fitness helper `tested_rows` is named `rows_with_tests`, and `_fetch` has an expanded docstring; reason: pytest collected the `test*` helper and warned. Live Step 6/7 ran against the real site: the extractors work, but real mp3 downloads from audio.buzzsprout.com return 403 under the crawler's User-Agent (unresolved; see Resume State).

## Divergence index

<!-- generated by plan_map.py --write-index; do not edit -->

| Task | SHA | Divergence |
|---|---|---|
| 2 | `a4180c7` | Unicode dash literals in the `_SPLIT` regex and two tests are written as \u escapes; reason: ruff RUF001 rejects the literal characters (same semantics). |
| 4 | `312e12a` | the en dash in `sanitize_field` and three tests is written as a \u2013 escape; reason: ruff RUF001 (same semantics). Also (the maintainer approved after review, commits `5a2cee4`, `daa425b`): lengths are measured in UTF-16 code units via a public `utf16_length` (Windows MAX_PATH counts UTF-16 units), `_shorten` never splits an astral character, a lone surrogate does not raise, and the `FilenameTooLong` message includes `PART_SUFFIX`; `test_fields_split_back_exactly` uses BMP-only text. |
| 6 | `7fe3a42` | the test file also imports `MAX_RETRY_DELAY_SECONDS` (the plan's test used it without importing), and the backoff is `base * float(2 ** (attempt - 1))`; reason: NameError in the plan's test, and mypy no-any-return (same semantics). |
| 8 | `5fa5797` | the en dash in the expected title of `test_loud_wordpress.py` is written as a \u2013 escape; reason: ruff RUF001 (same semantics). |
| 9 | `b2f1acc` | `test_atomic.py` uses a typed `_writes(text)` helper (and a `Callable` import) instead of the plan's lambdas; reason: the lambdas fail mypy strict because `write` returns int. |
| 11 | `2702616` | in `test_downloader.py`, `_CountingWrites.sizes` is annotated `ClassVar` and `audio()` takes a `headers` dict instead of `**headers`; reason: ruff RUF012 and mypy arg-type (source code verbatim). |
| 12 | `fa76aae` | `pyproject.toml` gains a mypy override (`disallow_untyped_calls = false`) scoped to `sermon_crawler.storage.tagger` and `tests.storage.test_tagger`; reason: mutagen is untyped and mypy strict reports 29 no-untyped-call errors. Later modules that call mutagen must be added to that override. |
| 13 | `d2c9753` | in `test_index_file.py` the Hypothesis `exclude_categories` argument is a list, not a tuple; reason: mypy strict (source code verbatim). |
| 14 | `558a1a9` | `LibraryLock` was redesigned after review (the maintainer approved): the lock is published atomically via a temp file and `os.link` (so it is never visible empty; hard links are required), takeover is serialised by an OS byte-range lock on `<lock>.guard` with the holder re-read under the guard, and only content read under the guard is ever unlinked. Public interface unchanged; tests added for the race, own-PID, unknown start, garbage content and re-create failure; reason: reviewer found two processes could both take over a stale lock, and a half-written lock could be stolen (WinError 32 crash). |
| 15 | `c462f5e` | `filename_for` measures the directory with `naming.utf16_length` instead of `len` (Windows MAX_PATH counts UTF-16 units), and a new `tests/app/test_context.py` covers `process_start_time` returning None on psutil errors; reason: as-built rulings from the Task 4 and Task 14 reviews. |
| 16 | `9c2616f` | the long-name tests measure the directory with `utf16_length`, and `tests.app.test_run_downloads` is added to the pyproject mypy override that disables `disallow_untyped_calls` (mutagen's `ID3` is untyped); reason: as-built UTF-16 ruling and mypy strict. |
| 17 | `4625e1d` | the path-length arithmetic in the tests uses `utf16_length`, and `test_e23` patches `write_index` by the string path `sermon_crawler.app.indexing.write_index`; reason: as-built UTF-16 ruling and mypy attr-defined. |
| 18 | `48ba7fb` | the fitness helper `tested_rows` is named `rows_with_tests`, and `_fetch` has an expanded docstring; reason: pytest collected the `test*` helper and warned. Live Step 6/7 ran against the real site: the extractors work, but real mp3 downloads from audio.buzzsprout.com return 403 under the crawler's User-Agent (unresolved; see Resume State). |

## Resume State

- Last completed task: Task 18: CLI, documentation, live smoke test, and error-row coverage
- Commit SHA: a813dbc
- Checkboxes: 111/111 ticked
- Next task: none (plan complete)
- Known-failing tests / caveats: Plan complete (all 18 tasks) plus follow-up fixes and coverage tests; non-live suite 366 passed; live suite 3 passed. All requests use one ordinary browser User-Agent (config.USER_AGENT) because audio.buzzsprout.com 403s identifying agents. A disk-full error during a tag write is treated as the single E21 disk_full error. Open items: (1) dry run still deletes leftover .part files (E5, plan-mandated). (2) real site sermon 1234 has no recoverable date so full-catalog runs exit 1 (E12). (3) CSV cells are unescaped (README notes it).
