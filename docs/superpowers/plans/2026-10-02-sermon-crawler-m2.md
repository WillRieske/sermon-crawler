# Sermon Crawler M2 (Wayback Archiving, Mutation Gate) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `sermons fetch` save every matched sermon page, mp3, and series page to the Wayback Machine (unless `--no-archive`), add `--archive-only`, and build the mutation-gate driver for the pure core.

**Architecture:** A new `archive/` package holds the Wayback adapter: `credentials.py` (IA keys), `wayback.py` (CDX lookup, raw snapshot fetch, Save Page Now 2 submit, job status, and user status, behind a `WaybackApi` protocol), `capture.py` (one URL from submission to verdict, with the per-minute pacing, slot waiting, and E33/E34 resubmission rules), and `freshness.py` (pure series-listing comparison). `app/archiving.py` runs the archive queue alongside the download or index step. It handles ordering (series pages, then sermon pages, then mp3s), deduplication, the `archived_urls` ledger, logs and counters, and the daily-cap circuit breaker. `scripts/mutation_gate.py` runs pytest-gremlins one domain module at a time, chunked under Windows' command-line limit.

**Tech Stack:** Python 3.12, uv, httpx (async), pydantic v2, selectolax, mutagen, structlog, psutil, python-dotenv (new); pytest, pytest-asyncio, pytest-xdist, hypothesis, import-linter, ruff, mypy (strict), pre-commit, gitlint, pytest-gremlins.

**Spec:** `docs/superpowers/specs/2026-10-01-sermon-crawler-design.md` (the base spec). This plan is milestone **M2**: Wayback archiving (spec §4.3 `archived_urls`, §5 step 0 credentials, the mode table, step 6, step 7's archive counters, §5.3, §5.4), error rows E24–E30 and E33–E35, and the mutation-gate driver (§8). It builds on the finished M1 code (`docs/superpowers/plans/2026-10-01-sermon-crawler-m1.md`, all 18 tasks done). The multi-church extension (`2026-10-02-sermon-crawler-multi-church-design.md`, milestones M3–M6) comes after this plan and is out of scope here.

## Global Constraints

- Everything in the M1 plan's Global Constraints still holds (Python 3.12, mypy strict over `src` and `tests`, domain purity, 100-character lines, conventional commits of 12–100 characters, the gate below).
- `archive` may import `domain` and the shared top-level modules (`clock`, `http`, `issues`, `config`), never `app` or `cli` (spec §4). `domain` never imports `archive`.
- Archive URLs, deduplicated within a run: each matched sermon's page URL (whatever its resolve outcome), each mp3 URL resolved `ok`, and each distinct series page among the matched sermons. Archive order: series pages, then sermon pages, then mp3s (spec §5 step 6), each kind finished before the next starts.
- CDX lookup: `GET https://web.archive.org/cdx/search/cdx?url=<url>&filter=statuscode:[23]..&limit=-1`. Any record means a snapshot exists. If the lookup fails, do **not** submit (E24).
- Raw snapshot fetch: `https://web.archive.org/web/<timestamp>id_/<url>`.
- Save Page Now: `POST https://web.archive.org/save` with form fields `url` and `skip_first_archive=1`, plus `force_get=1` for mp3s. With keys, send `Authorization: LOW <access>:<secret>` and poll `/save/status/<job_id>`. Without keys, submit anonymously and record `submitted`.
- User status (keys only): `GET https://web.archive.org/save/status/user?_t=<random>` returns `{"available": N, "processing": M}`. Read it before each submission and wait while `available` is 0 (E33).
- Pacing: at most 6 submissions per minute with keys and 2 without. At most `min(3, available)` capture jobs at once.
- Still pending after **15 minutes**: record `submitted`, warning `capture_pending` (E26).
- E34 (`error:too-many-requests`): wait **20 s** and resubmit, counting as a retry attempt (3 attempts in all). After the last attempt, record `failed`.
- Daily caps (E27): `error:max-daily-bandwidth`, `error:max-daily-bandwidth-from-ip`, `error:max-daily-bandwidth-host`, or HTTP 429 from SPN2 after retries. These stop the archive queue only; log one error; count the rest as `archive deferred`.
- `archived_urls(url, status, snapshot_timestamp, checked_at)`, `status` ∈ {`archived`, `submitted`, `failed`}. Only `archived` is final; the other two are re-checked against CDX by the next run. Series pages are re-checked every run regardless of the ledger.
- Credentials: `IA_ACCESS_KEY` and `IA_SECRET_KEY` come from the environment, else from `.env` in the working directory. Both present: authenticated. Neither: anonymous. Exactly one: usage error, exit 2 (E1). Keys are never logged.
- Mode table (spec §5): (none) download+archive; `--no-archive` download; `--index` index+archive; `--index --no-archive` index; `--archive-only` archive; `--dry-run` with any of these: nothing but filenames. `--index --archive-only` and `--archive-only --no-archive` exit 2.
- Mutation testing runs on `domain/` only, on demand, never in the gate (spec §8).

**The gate** (from the repo root; every task ends by running it). It is unchanged from M1:

```bash
uv run ruff format . && uv run ruff check --fix . && uv run lint-imports && uv run mypy && uv run pytest --no-testmon -n auto -q -m "not live"
```

## Decisions this plan makes

The spec leaves the following open, or says something the code or the SPN2 doc does not support. Each is settled here; the task that implements it repeats the reason.

1. **No status string exists for the per-account captures-per-day cap.** The SPN2 doc (fetched 2026-10-02) lists `status_ext` values for the three bandwidth caps, but none for "Max captures per day". Spec E27's "an account daily-capture cap" is therefore handled through its last clause: HTTP 429 from `POST /save` after retries.
2. **Anonymous submissions are unverified.** The SPN2 doc says `/save` "requires authentication", yet it also lists anonymous limits. This plan submits anonymously by `POST /save` with no `Authorization` header, accepts any 2xx as `submitted`, and treats a non-2xx as E25. A manual checklist item (Task 8) verifies it once against the real service. No automated test submits to the real Wayback Machine.
3. **A failed SPN2 refusal may arrive in a non-2xx body.** `Wayback.submit` reads `status_ext` from a failed response's JSON body before treating the failure as HTTP-only. Otherwise a 429 that carries `error:user-session-limit` would trip the daily-cap breaker.
4. **Status-poll failure.** If `/save/status/<job_id>` cannot be read after retries, the URL is recorded `submitted` (so the next run re-checks it via CDX) and an error `capture_status_unknown` is logged. The spec has no row for this case.
5. **User-status read failure.** If `/save/status/user` fails, the submission goes ahead. SPN2 itself refuses a submission that has no free slot, and that refusal is E33.
6. **Series live listing fetch failure.** If the live series page cannot be read, an error `series_listing_failed` is logged and the page is not saved, the same behavior as E28. The spec has no row for this case.
7. **An extra summary counter, `archive submitted`.** It counts captures that were accepted but never confirmed (anonymous, still pending, or status unknown). Counting them as `archived` would claim captures nobody has confirmed. Like M1's `matched`, it goes beyond the spec's list on purpose.
8. **The daily cap closes the submit gate.** Jobs already waiting for their submission turn are deferred, not submitted after the cap.
9. **The Wayback Machine gets its own `httpx.AsyncClient`** with a 120 s timeout. CDX lookups took more than 60 s on 2026-10-02. The keys travel only in that client's per-request `Authorization` header, so they can never be sent to a church site.
10. **Credentials are validated on every `fetch`,** including `--no-archive`, as spec §5 step 0 says ("Validate arguments and credentials").
11. **The archive step opens its own ledger connection.** Download and archive steps run concurrently in one thread, and each SQLite write is a single committed statement with no `await` inside a transaction. Two connections therefore never hold conflicting locks.
12. **New `archive/` modules beyond the spec's list.** Besides `wayback.py` and `freshness.py` (spec §4), the package gains `credentials.py` and `capture.py`. They keep the HTTP adapter separate from the capture state machine.
13. **The mutation-gate driver is built, not just designed.** Spec §8 says to design it in M2 and "build it when it is" needed. At the end of M1 (measured 2026-10-02), the non-live suite's node IDs total **30,937 characters**. pytest-gremlins puts all of them, plus a fixed prefix, on one coverage subprocess command line, and Windows caps that at about 32,767. M2's own new tests push a bare `pytest --gremlins` past the limit, so Task 9 builds the driver. The spec's module names `domain/filenames.py` and `domain/passages.py` are, in the code, `domain/naming.py` and `domain/bible.py`.

## File map

```text
.env.example                     IA key names (Task 2)
.gitignore                       + mutation-gate outputs (Task 9)
.importlinter                    + archive in the layer contracts (Task 2)
pyproject.toml                   + python-dotenv; mypy covers scripts/ (Tasks 2, 9)
README.md, docs/manual-checklist.md          archiving docs (Task 8); mutation gate (Task 9)
docs/mutation/<module>.json, docs/mutation/survivors.md   gate evidence (Task 9)
scripts/mutation_gate.py         chunked pytest-gremlins driver (Task 9)
src/sermon_crawler/
  config.py                      + Wayback limits and timings (Task 2)
  cli.py                         + --no-archive, --archive-only, keys, Wayback client (Task 8)
  archive/
    __init__.py
    credentials.py               IaKeys, KeysIncomplete, load_keys (Task 2)
    wayback.py                   WaybackApi, Wayback, JobStatus, SpnRefused, CdxUnreadable,
                                 parse_newest_snapshot, snapshot_url (Task 3)
    capture.py                   SubmitGate, GateClosed, Capturer, CaptureOutcome,
                                 CaptureResult (Task 4)
    freshness.py                 Freshness, compare_listings (Task 5)
  sources/protocol.py            + series_listing, parse_series_listing (Task 5)
  sources/loud_wordpress.py      + series_listing, parse_series_listing (Task 5)
  storage/ledger.py              + archived_urls, ArchiveRecord, ArchiveStatus (Task 1)
  app/context.py                 + FetchOptions.archive/.archive_only/.ia_keys, Deps.wayback,
                                 RunContext.archive_capped/.capture_slots (Tasks 6, 8)
  app/summary.py                 + archive counters and lines (Tasks 6, 7)
  app/archiving.py               archive_step, plan_jobs, ArchiveJob, Kind (Tasks 6, 7)
  app/run.py                     archive step alongside download/index (Task 6)
tests/
  fakes.py                       + FakeWayback; FakeSource series listings (Tasks 4, 5)
  app/conftest.py                + archive flags, Harness.wayback, RunOutcome.counts (Task 6)
  app/test_run_archive.py        run-level archive tests, E24-E30, E33-E35 (Tasks 6, 7)
  archive/                       test_credentials, test_wayback, test_capture, test_freshness
  fixtures/wayback/              CDX, SPN2, and snapshot fixtures (Tasks 3, 5)
  scripts/test_mutation_gate.py  driver tests (Task 9)
  storage/test_ledger.py, sources/test_loud_wordpress.py, test_cli.py, test_live.py,
  app/test_summary.py, fitness/test_error_rows_have_tests.py    extended
```

Every new test directory gets an empty `__init__.py`, as in M1, so modules import as `tests.<dir>.<module>`.

---

### Task 1: The `archived_urls` ledger table

**Files:**

- Modify: `src/sermon_crawler/storage/ledger.py`
- Test: `tests/storage/test_ledger.py`

**Interfaces:**

- Consumes: the M1 `Ledger` (`Ledger(path)`, context manager, `download_record`, `owner_of`, `record_download`).
- Produces: `ArchiveStatus = Literal["archived", "submitted", "failed"]`.
- Produces: `ArchiveRecord(url: str, status: ArchiveStatus, snapshot_timestamp: str | None, checked_at: datetime)`.
- Produces: `Ledger.archive_record(url: str) -> ArchiveRecord | None`.
- Produces: `Ledger.record_archive(url: str, *, status: ArchiveStatus, snapshot_timestamp: str | None, checked_at: datetime) -> None` (upsert).
- A ledger file written by M1 gains the new table the first time M2 opens it (`CREATE TABLE IF NOT EXISTS`); no migration is needed.

- [x] **Step 1: Write the failing tests**

Append to `tests/storage/test_ledger.py`. Merge the new imports into the file's existing import block: `sqlite3` and `contextlib.closing` from the standard library, `pytest`, and `ArchiveRecord` from `sermon_crawler.storage.ledger`.

```python
import sqlite3
from contextlib import closing

import pytest

from sermon_crawler.storage.ledger import ArchiveRecord

PAGE = "https://grace.example.org/sermons/example-sermon-thirty-six/"

M1_SCHEMA = """
CREATE TABLE downloads (
    church TEXT NOT NULL,
    sermon_id INTEGER NOT NULL,
    filename TEXT NOT NULL COLLATE NOCASE,
    audio_url TEXT NOT NULL,
    downloaded_at TEXT NOT NULL,
    PRIMARY KEY (church, sermon_id)
);
"""


def test_records_and_reads_back_an_archive_status(tmp_path: Path) -> None:
    with Ledger(tmp_path / "state.db") as ledger:
        assert ledger.archive_record(PAGE) is None
        ledger.record_archive(
            PAGE, status="archived", snapshot_timestamp="20250929120000", checked_at=START
        )
        assert ledger.archive_record(PAGE) == ArchiveRecord(
            PAGE, "archived", "20250929120000", START
        )


def test_recording_an_archive_status_again_replaces_it(tmp_path: Path) -> None:
    later = START + timedelta(days=1)
    with Ledger(tmp_path / "state.db") as ledger:
        ledger.record_archive(PAGE, status="submitted", snapshot_timestamp=None, checked_at=START)
        ledger.record_archive(
            PAGE, status="archived", snapshot_timestamp="20261002080000", checked_at=later
        )
        assert ledger.archive_record(PAGE) == ArchiveRecord(
            PAGE, "archived", "20261002080000", later
        )


def test_an_m1_ledger_gains_the_archive_table_when_opened(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(M1_SCHEMA)
    with Ledger(path) as ledger:
        ledger.record_archive(PAGE, status="failed", snapshot_timestamp=None, checked_at=START)
        record = ledger.archive_record(PAGE)
    assert record is not None
    assert record.status == "failed"


def test_the_database_rejects_an_unknown_archive_status(tmp_path: Path) -> None:
    with Ledger(tmp_path / "state.db") as ledger, pytest.raises(sqlite3.IntegrityError):
        ledger.record_archive(
            PAGE,
            status="done",  # type: ignore[arg-type]
            snapshot_timestamp=None,
            checked_at=START,
        )
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/storage/test_ledger.py -q`
Expected: FAIL with `ImportError: cannot import name 'ArchiveRecord'`.

- [x] **Step 3: Add the table and methods**

In `src/sermon_crawler/storage/ledger.py`:

1. Change `from dataclasses import dataclass` to keep it and add `from typing import Literal` below it.
2. Append the new table to `_SCHEMA`, inside the same triple-quoted string, after the `downloads` table:

   ```sql
   CREATE TABLE IF NOT EXISTS archived_urls (
       url TEXT PRIMARY KEY,
       status TEXT NOT NULL CHECK (status IN ('archived', 'submitted', 'failed')),
       snapshot_timestamp TEXT,
       checked_at TEXT NOT NULL
   );
   ```

3. Add after `DownloadRecord`:

   ```python
   ArchiveStatus = Literal["archived", "submitted", "failed"]


   @dataclass(frozen=True)
   class ArchiveRecord:
       """What the last check learned about a URL's Wayback capture (spec section 4.3).

       Only ``archived`` is final; ``submitted`` and ``failed`` are re-checked by the next run.
       """

       url: str
       status: ArchiveStatus
       snapshot_timestamp: str | None
       checked_at: dt.datetime
   ```

4. Add these methods to `Ledger`, after `record_download`:

```python
    def archive_record(self, url: str) -> ArchiveRecord | None:
        """Return the URL's archive record, if any."""
        row = self._db.execute(
            "SELECT status, snapshot_timestamp, checked_at FROM archived_urls WHERE url = ?",
            (url,),
        ).fetchone()
        if row is None:
            return None
        # The CHECK constraint keeps status within ArchiveStatus, as download_record trusts
        # its row too.
        return ArchiveRecord(url, row[0], row[1], dt.datetime.fromisoformat(row[2]))

    def record_archive(
        self,
        url: str,
        *,
        status: ArchiveStatus,
        snapshot_timestamp: str | None,
        checked_at: dt.datetime,
    ) -> None:
        """Insert or replace the URL's archive record."""
        with self._db:
            self._db.execute(
                "INSERT INTO archived_urls (url, status, snapshot_timestamp, checked_at) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT (url) DO UPDATE SET status = excluded.status, "
                "snapshot_timestamp = excluded.snapshot_timestamp, "
                "checked_at = excluded.checked_at",
                (url, status, snapshot_timestamp, checked_at.isoformat()),
            )
```

- [x] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/storage/test_ledger.py -q`
Expected: PASS (all old and new ledger tests).

- [x] **Step 5: Run the gate, then commit**

```bash
git add src/sermon_crawler/storage/ledger.py tests/storage/test_ledger.py
git commit -m "feat(storage): add the archived_urls ledger table"
```

---

> **As built (`10ff648`):** matches plan. Later changed by `55ae307`: a stored archive status outside `ArchiveStatus` now raises `ValueError` instead of being trusted silently.

### Task 2: Archive package, IA credentials, Wayback limits, layer contracts

**Files:**

- Create: `src/sermon_crawler/archive/__init__.py`, `src/sermon_crawler/archive/credentials.py`, `.env.example`
- Modify: `src/sermon_crawler/config.py`, `.importlinter`, `pyproject.toml` and `uv.lock` (via `uv add`)
- Test: `tests/archive/__init__.py` (empty), `tests/archive/test_credentials.py`

**Interfaces:**

- Produces: `IaKeys(access: str, secret: str)`, frozen. `secret` is excluded from `repr`. `IaKeys.authorization() -> str` returns `"LOW <access>:<secret>"`.
- Produces: `KeysIncomplete(Exception)`, raised when exactly one key is set (E1).
- Produces: `load_keys(environ: Mapping[str, str], dotenv_path: Path) -> IaKeys | None`. The environment wins over `.env`; blank values count as unset.
- Produces: config constants `WAYBACK_TIMEOUT_SECONDS = 120.0`, `ARCHIVE_CONCURRENCY = 3`, `SUBMITS_PER_MINUTE_WITH_KEYS = 6`, `SUBMITS_PER_MINUTE_ANONYMOUS = 2`, `SLOT_WAIT_SECONDS = 30.0`, `CAPTURE_POLL_SECONDS = 10.0`, `CAPTURE_PENDING_TIMEOUT = timedelta(minutes=15)`, `TARGET_RATE_LIMIT_WAIT_SECONDS = 20.0`.

- [x] **Step 1: Add python-dotenv**

Run: `uv add "python-dotenv>=1.0"`
Expected: `pyproject.toml` `dependencies` gains `"python-dotenv>=1.0"` and `uv.lock` updates. python-dotenv ships type information, so mypy needs no override.

- [x] **Step 2: Write the failing tests**

Create empty `tests/archive/__init__.py`, then `tests/archive/test_credentials.py`:

```python
from pathlib import Path

import pytest

from sermon_crawler.archive.credentials import IaKeys, KeysIncomplete, load_keys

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
```

- [x] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/archive/test_credentials.py -q`
Expected: FAIL with `No module named 'sermon_crawler.archive'`.

- [x] **Step 4: Implement the package and the credentials module**

`src/sermon_crawler/archive/__init__.py`:

```python
"""Wayback Machine archiving (spec section 5, step 6)."""
```

`src/sermon_crawler/archive/credentials.py`:

```python
"""Internet Archive keys, from the environment or ``.env`` (spec section 5.3)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ACCESS_KEY = "IA_ACCESS_KEY"
SECRET_KEY = "IA_SECRET_KEY"


@dataclass(frozen=True)
class IaKeys:
    """An Internet Archive key pair. The secret is left out of ``repr`` so it is never logged."""

    access: str
    secret: str = field(repr=False)

    def authorization(self) -> str:
        """The ``Authorization`` header value Save Page Now expects."""
        return f"LOW {self.access}:{self.secret}"


class KeysIncomplete(Exception):
    """Exactly one of the two keys is set: a usage error (spec E1)."""


def load_keys(environ: Mapping[str, str], dotenv_path: Path) -> IaKeys | None:
    """Both keys, or None when neither is set. The environment wins over ``.env``."""
    from_file: Mapping[str, str | None] = (
        dotenv_values(dotenv_path) if dotenv_path.is_file() else {}
    )
    values = {
        name: (environ.get(name) or from_file.get(name) or "").strip()
        for name in (ACCESS_KEY, SECRET_KEY)
    }
    present = [name for name, value in values.items() if value]
    if not present:
        return None
    if len(present) == 1:
        missing = SECRET_KEY if present == [ACCESS_KEY] else ACCESS_KEY
        msg = (
            f"{present[0]} is set but {missing} is not; set both to archive with keys, "
            "or neither to archive anonymously"
        )
        raise KeysIncomplete(msg)
    return IaKeys(access=values[ACCESS_KEY], secret=values[SECRET_KEY])
```

- [x] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/archive/test_credentials.py -q`
Expected: PASS.

- [x] **Step 6: Add the Wayback constants**

Append to `src/sermon_crawler/config.py`:

```python

# Wayback Machine (spec section 5.4). Save Page Now's limits change, so each is a constant.
# CDX lookups were seen taking over a minute on 2026-10-02, hence the longer timeout.
WAYBACK_TIMEOUT_SECONDS = 120.0
ARCHIVE_CONCURRENCY = 3  # capture jobs at once; the slot check keeps it within `available`
SUBMITS_PER_MINUTE_WITH_KEYS = 6  # SPN2 allows 7
SUBMITS_PER_MINUTE_ANONYMOUS = 2  # SPN2 allows 3
SLOT_WAIT_SECONDS = 30.0  # E33: wait this long before asking for a free slot again
CAPTURE_POLL_SECONDS = 10.0  # between job-status checks
CAPTURE_PENDING_TIMEOUT = timedelta(minutes=15)  # E26
TARGET_RATE_LIMIT_WAIT_SECONDS = 20.0  # E34
```

- [x] **Step 7: Put `archive` under the layer contracts**

In `.importlinter`:

- In `[importlinter:contract:domain-is-pure]`, add `sermon_crawler.archive` to `forbidden_modules` (after `sermon_crawler.sources`).
- In `[importlinter:contract:adapters-never-import-app]`, add `sermon_crawler.archive` to `source_modules` (after `sermon_crawler.storage`).

Run: `uv run lint-imports`
Expected: `Contracts: 3 kept, 0 broken.`

- [x] **Step 8: Document the key names**

Create `.env.example`:

```text
# Internet Archive keys for Wayback archiving: https://archive.org/account/s3.php
# Copy this file to .env (which git ignores) and fill in both values, or leave both empty to
# archive anonymously, which is much slower (2 captures a minute, 200 a day).
IA_ACCESS_KEY=
IA_SECRET_KEY=
```

- [x] **Step 9: Run the gate, then commit**

```bash
git add pyproject.toml uv.lock .importlinter .env.example src/sermon_crawler/config.py src/sermon_crawler/archive tests/archive
git commit -m "feat(archive): read Internet Archive keys and add Wayback limits"
```

---

> **As built (`f64ed6d`):** matches plan. Later changed by `461d70b`: blank keys count as unset and an unreadable `.env` is reported as `KeysUnreadable`. Later changed by `ce90170`: `load_keys` raises a new `KeysMalformed` for a key holding a space, control or non-ASCII character, so a malformed key never reaches a request header; reason: review finding (h11 quotes a malformed `Authorization` header in full, which put the IA secret in `errors.jsonl`). `Clock` gains `monotonic()`, so every `Clock` fake must implement it.

### Task 3: The Wayback client

**Files:**

- Create: `src/sermon_crawler/archive/wayback.py`
- Create fixtures: `tests/fixtures/wayback/cdx_hit.txt`, `cdx_miss.txt`, `submit_job.json`, `submit_refused.json`, `status_success.json`, `status_pending.json`, `status_error.json`, `user_status_free.json`, `user_status_full.json`
- Test: `tests/archive/test_wayback.py`

**Interfaces:**

- Consumes: `IaKeys` (Task 2), `Clock`, `request_with_retry` (M1; retries 429/5xx/transport errors three times, then raises `httpx.HTTPStatusError` or the transport error).
- Produces constants: `WEB = "https://web.archive.org"`, `CDX_URL`, `SAVE_URL = "https://web.archive.org/save"`, `STATUS_URL = "https://web.archive.org/save/status"`, `CDX_STATUS_FILTER = "statuscode:[23].."`.
- Produces: `CdxUnreadable(ValueError)`; `SpnRefused(Exception)` with `.status_ext: str` and `.message: str`.
- Produces pydantic models: `JobStatus(status: Literal["pending", "success", "error"], status_ext: str | None, timestamp: str | None, message: str)`, `SubmitReply`, `UserStatus(available: int, processing: int)`.
- Produces: `parse_newest_snapshot(text: str) -> str | None` and `snapshot_url(url: str, timestamp: str) -> str`.
- Produces: `WaybackApi` protocol, the seam the archive step depends on:
  - `authenticated: bool` (read-only property);
  - `async newest_snapshot(url) -> str | None`: the 14-digit timestamp of the newest 2xx/3xx capture, or None. Raises `httpx.HTTPError` or `CdxUnreadable` (E24).
  - `async fetch_snapshot(url, timestamp) -> str`: the raw captured HTML. Raises `httpx.HTTPError` (E29).
  - `async available_slots() -> int`: keys only.
  - `async submit(url, *, force_get) -> str | None`: the job id with keys, None anonymously. Raises `SpnRefused` for an SPN2 error status (found in a 2xx body or in a failed response's body), `httpx.HTTPStatusError` for any other failure, and `ValueError` when a keyed 2xx reply is not the JSON SPN2 documents (Task 4's `Capturer` records that as `FAILED`).
  - `async job_status(job_id) -> JobStatus`.
- Produces: `Wayback(client: httpx.AsyncClient, clock: Clock, keys: IaKeys | None)`, the real implementation.

The fixtures are modelled on the SPN2 doc's examples (`docs.google.com/document/d/1Nsv52MvSjbLb2PCpHlat0gkzw0EvtSgpKHu4mk0MnrA`, fetched 2026-10-02) and on a real CDX reply (seven space-separated fields, the timestamp second). They are not captured from a real submission: submitting would create a real Wayback capture.

- [x] **Step 1: Create the fixtures**

`tests/fixtures/wayback/cdx_hit.txt` (one line, ending in a newline):

```text
org,example,grace)/sermons/example-sermon-thirty-six 20250929120000 https://grace.example.org/sermons/example-sermon-thirty-six/ text/html 200 EXAMPLEDIGEST234567EXAMPLEDIGEST 1000
```

`tests/fixtures/wayback/cdx_miss.txt`: an empty file (zero bytes; CDX answers a miss with an empty body). Create it with `New-Item -ItemType File tests/fixtures/wayback/cdx_miss.txt` or the Write tool with empty content.

`tests/fixtures/wayback/submit_job.json`:

```json
{"url": "https://grace.example.org/sermons/example-sermon-thirty-six/", "job_id": "00000000-0000-4000-8000-000000000001"}
```

`tests/fixtures/wayback/submit_refused.json`:

```json
{"status": "error", "status_ext": "error:user-session-limit", "message": "User has reached the limit of concurrent active capture sessions."}
```

`tests/fixtures/wayback/status_success.json`:

```json
{"status": "success", "job_id": "00000000-0000-4000-8000-000000000001", "original_url": "https://grace.example.org/sermons/example-sermon-thirty-six/", "timestamp": "20261001130000", "duration_sec": 5.0, "resources": ["https://grace.example.org/sermons/example-sermon-thirty-six/"]}
```

`tests/fixtures/wayback/status_pending.json`:

```json
{"status": "pending", "job_id": "00000000-0000-4000-8000-000000000002", "resources": []}
```

`tests/fixtures/wayback/status_error.json`:

```json
{"status": "error", "exception": "[Errno -2] Name or service not known", "status_ext": "error:invalid-host-resolution", "job_id": "00000000-0000-4000-8000-000000000003", "message": "Couldn't resolve host for http://host1.example.net", "resources": []}
```

`tests/fixtures/wayback/user_status_free.json`:

```json
{"available": 12, "processing": 3}
```

`tests/fixtures/wayback/user_status_full.json`:

```json
{"available": 0, "processing": 5}
```

- [x] **Step 2: Write the failing tests**

`tests/archive/test_wayback.py`:

```python
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from structlog.testing import capture_logs

from sermon_crawler.archive.credentials import IaKeys
from sermon_crawler.archive.wayback import (
    CDX_STATUS_FILTER,
    CDX_URL,
    SAVE_URL,
    STATUS_URL,
    CdxUnreadable,
    SpnRefused,
    Wayback,
    parse_newest_snapshot,
    snapshot_url,
)
from tests.fakes import START, FakeClock

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "wayback"
SECRET = "s3cr3t-value"
KEYS = IaKeys("acc355", SECRET)
PAGE = "https://grace.example.org/sermons/example-sermon-thirty-six/"
JOB = "00000000-0000-4000-8000-000000000001"

Handler = Callable[[httpx.Request], httpx.Response]


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_json(name: str) -> httpx.Response:
    return httpx.Response(200, json=json.loads(fixture(name)))


@asynccontextmanager
async def wayback(
    handler: Handler, keys: IaKeys | None = KEYS
) -> AsyncIterator[tuple[Wayback, list[httpx.Request]]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(record)) as client:
        yield Wayback(client, FakeClock(), keys), seen


def form(request: httpx.Request) -> dict[str, list[str]]:
    return parse_qs(request.content.decode())


async def test_cdx_lookup_asks_for_the_newest_2xx_or_3xx_capture() -> None:
    async with wayback(lambda _: httpx.Response(200, text=fixture("cdx_hit.txt"))) as (api, seen):
        assert await api.newest_snapshot(PAGE) == "20250929120000"
    [request] = seen
    assert str(request.url).split("?")[0] == CDX_URL
    assert dict(request.url.params) == {"url": PAGE, "filter": CDX_STATUS_FILTER, "limit": "-1"}


async def test_an_empty_cdx_reply_means_no_snapshot() -> None:
    async with wayback(lambda _: httpx.Response(200, text=fixture("cdx_miss.txt"))) as (api, _):
        assert await api.newest_snapshot(PAGE) is None


@pytest.mark.parametrize("body", ["<html>Too many requests</html>", "only-one-field\n"])
def test_a_cdx_reply_that_is_not_cdx_records_is_unreadable(body: str) -> None:
    with pytest.raises(CdxUnreadable):
        parse_newest_snapshot(body)


def test_the_newest_snapshot_is_the_last_record() -> None:
    older = "com,x)/ 20200101000000 https://x/ text/html 200 AAA 1\n"
    assert parse_newest_snapshot(older + fixture("cdx_hit.txt")) == "20250929120000"


async def test_a_failed_cdx_lookup_raises() -> None:
    async with wayback(lambda _: httpx.Response(404)) as (api, _):
        with pytest.raises(httpx.HTTPStatusError):
            await api.newest_snapshot(PAGE)


async def test_a_snapshot_is_fetched_raw() -> None:
    async with wayback(lambda _: httpx.Response(200, text="<html>then</html>")) as (api, seen):
        assert await api.fetch_snapshot(PAGE, "20250929120000") == "<html>then</html>"
    assert str(seen[0].url) == snapshot_url(PAGE, "20250929120000")
    assert snapshot_url(PAGE, "20250929120000") == (
        f"https://web.archive.org/web/20250929120000id_/{PAGE}"
    )


async def test_submit_with_keys_posts_the_form_and_returns_the_job_id() -> None:
    async with wayback(lambda _: fixture_json("submit_job.json")) as (api, seen):
        assert await api.submit(PAGE, force_get=False) == JOB
    [request] = seen
    assert (request.method, str(request.url)) == ("POST", SAVE_URL)
    assert request.headers["Authorization"] == f"LOW acc355:{SECRET}"
    assert request.headers["Accept"] == "application/json"
    assert form(request) == {"url": [PAGE], "skip_first_archive": ["1"]}


async def test_submit_asks_for_a_plain_get_for_audio() -> None:
    async with wayback(lambda _: fixture_json("submit_job.json")) as (api, seen):
        await api.submit("https://cdn.example/1.mp3", force_get=True)
    assert form(seen[0])["force_get"] == ["1"]


async def test_an_anonymous_submit_sends_no_keys_and_returns_no_job() -> None:
    saving = httpx.Response(200, text="<html>Saving</html>")
    async with wayback(lambda _: saving, keys=None) as (api, seen):
        assert await api.submit(PAGE, force_get=False) is None
    assert "Authorization" not in seen[0].headers


async def test_a_refusal_in_a_2xx_reply_raises_spn_refused() -> None:
    async with wayback(lambda _: fixture_json("submit_refused.json")) as (api, _):
        with pytest.raises(SpnRefused) as refused:
            await api.submit(PAGE, force_get=False)
    assert refused.value.status_ext == "error:user-session-limit"


async def test_a_refusal_in_a_failed_reply_raises_spn_refused() -> None:
    body = {"status": "error", "status_ext": "error:max-daily-bandwidth", "message": "5GB"}
    async with wayback(lambda _: httpx.Response(400, json=body)) as (api, _):
        with pytest.raises(SpnRefused) as refused:
            await api.submit(PAGE, force_get=False)
    assert refused.value.status_ext == "error:max-daily-bandwidth"


async def test_a_429_without_a_status_is_retried_then_raised() -> None:
    async with wayback(lambda _: httpx.Response(429, text="slow down")) as (api, seen):
        with pytest.raises(httpx.HTTPStatusError) as failure:
            await api.submit(PAGE, force_get=False)
    assert failure.value.response.status_code == 429
    assert len(seen) == 3  # the M1 retry policy: three attempts


async def test_a_keyed_reply_that_is_not_json_raises_value_error() -> None:
    saving = httpx.Response(200, text="<html>Saving</html>")
    async with wayback(lambda _: saving) as (api, _):
        with pytest.raises(ValueError):  # Capturer records it as FAILED
            await api.submit(PAGE, force_get=False)


async def test_a_reply_without_a_job_id_is_refused() -> None:
    async with wayback(lambda _: httpx.Response(200, json={"url": PAGE})) as (api, _):
        with pytest.raises(SpnRefused, match="no job id"):
            await api.submit(PAGE, force_get=False)


@pytest.mark.parametrize(
    ("name", "status", "status_ext", "timestamp"),
    [
        ("status_success.json", "success", None, "20261001130000"),
        ("status_pending.json", "pending", None, None),
        ("status_error.json", "error", "error:invalid-host-resolution", None),
    ],
)
async def test_job_status_reads_each_state(
    name: str, status: str, status_ext: str | None, timestamp: str | None
) -> None:
    async with wayback(lambda _: fixture_json(name)) as (api, seen):
        result = await api.job_status(JOB)
    assert (result.status, result.status_ext, result.timestamp) == (status, status_ext, timestamp)
    assert str(seen[0].url) == f"{STATUS_URL}/{JOB}"
    assert seen[0].headers["Authorization"] == f"LOW acc355:{SECRET}"


@pytest.mark.parametrize(
    ("name", "available"), [("user_status_free.json", 12), ("user_status_full.json", 0)]
)
async def test_user_status_reads_the_free_slots(name: str, available: int) -> None:
    async with wayback(lambda _: fixture_json(name)) as (api, seen):
        assert await api.available_slots() == available
    [request] = seen
    assert str(request.url).split("?")[0] == f"{STATUS_URL}/user"
    assert request.url.params["_t"] == str(int(START.timestamp() * 1000))  # cache buster
    assert request.headers["Authorization"] == f"LOW acc355:{SECRET}"


async def test_user_status_without_keys_is_a_programming_error() -> None:
    async with wayback(lambda _: fixture_json("user_status_free.json"), keys=None) as (api, _):
        with pytest.raises(RuntimeError):
            await api.available_slots()


async def test_the_secret_never_reaches_the_console_log() -> None:
    replies = iter([httpx.Response(503), fixture_json("submit_job.json")])
    async with wayback(lambda _: next(replies)) as (api, _):
        with capture_logs() as logs:
            await api.submit(PAGE, force_get=False)
    assert logs  # the retry was logged
    assert SECRET not in repr(logs)
```

- [x] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/archive/test_wayback.py -q`
Expected: FAIL with `No module named 'sermon_crawler.archive.wayback'`.

- [x] **Step 4: Implement `wayback.py`**

`src/sermon_crawler/archive/wayback.py`:

```python
"""The Wayback Machine: CDX lookups, raw snapshots, and Save Page Now 2 (spec section 5, step 6).

Endpoints and reply shapes follow the SPN2 public API doc (spec section 5.4).
"""

from __future__ import annotations

from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel

from sermon_crawler.archive.credentials import IaKeys
from sermon_crawler.clock import Clock
from sermon_crawler.http import request_with_retry

WEB = "https://web.archive.org"
CDX_URL = f"{WEB}/cdx/search/cdx"
SAVE_URL = f"{WEB}/save"
STATUS_URL = f"{WEB}/save/status"
# Only 2xx and 3xx captures count as a snapshot of the URL.
CDX_STATUS_FILTER = "statuscode:[23].."
# SPN2 replies in JSON only when asked to.
_JSON = {"Accept": "application/json"}


class CdxUnreadable(ValueError):
    """CDX answered, but not with CDX records (spec E24)."""


class SpnRefused(Exception):
    """Save Page Now answered a submission with an error status (spec E25, E27, E33-E35)."""

    def __init__(self, status_ext: str, message: str) -> None:
        super().__init__(f"{status_ext}: {message}" if message else status_ext)
        self.status_ext = status_ext
        self.message = message


class SubmitReply(BaseModel):
    """What ``POST /save`` returns on success; ``_refusal`` reads an error status first."""

    job_id: str | None = None


class JobStatus(BaseModel):
    """What ``/save/status/<job_id>`` returns."""

    status: Literal["pending", "success", "error"]
    status_ext: str | None = None
    timestamp: str | None = None
    message: str = ""


class UserStatus(BaseModel):
    """What ``/save/status/user`` returns."""

    available: int
    processing: int


class WaybackApi(Protocol):
    """The Wayback Machine calls the archive step makes; tests substitute a fake."""

    @property
    def authenticated(self) -> bool:
        """True when submissions carry Internet Archive keys."""
        ...

    async def newest_snapshot(self, url: str) -> str | None:
        """The newest 2xx/3xx snapshot's timestamp, or None; raises if CDX fails (E24)."""
        ...

    async def fetch_snapshot(self, url: str, timestamp: str) -> str:
        """The page as captured at ``timestamp``; raises if it cannot be fetched (E29)."""
        ...

    async def available_slots(self) -> int:
        """Free capture sessions on the account (keys only)."""
        ...

    async def submit(self, url: str, *, force_get: bool) -> str | None:
        """Ask for a capture; the job id with keys, None when anonymous."""
        ...

    async def job_status(self, job_id: str) -> JobStatus:
        """The state of a submitted capture job."""
        ...


def parse_newest_snapshot(text: str) -> str | None:
    """The timestamp of the last CDX record in ``text``, or None if there is none."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    fields = lines[-1].split()
    timestamp = fields[1] if len(fields) > 1 else ""
    if not (len(timestamp) == 14 and timestamp.isascii() and timestamp.isdecimal()):
        msg = f"not a CDX record: {lines[-1][:200]!r}"
        raise CdxUnreadable(msg)
    return timestamp


def snapshot_url(url: str, timestamp: str) -> str:
    """The raw (``id_``) replay URL: the page as captured, without Wayback's link rewriting."""
    return f"{WEB}/web/{timestamp}id_/{url}"


def _refusal(response: httpx.Response) -> SpnRefused | None:
    """The SPN2 error status in a reply body, if the body carries one."""
    try:
        body: Any = response.json()
    except ValueError:  # not JSON (an HTML page, an empty body)
        return None
    if not isinstance(body, dict) or not isinstance(body.get("status_ext"), str):
        return None
    message = body.get("message")
    return SpnRefused(body["status_ext"], message if isinstance(message, str) else "")


class Wayback:
    """The real Wayback Machine, reached through its own client (keys never leave it)."""

    def __init__(self, client: httpx.AsyncClient, clock: Clock, keys: IaKeys | None) -> None:
        self._client = client
        self._clock = clock
        self._keys = keys

    @property
    def authenticated(self) -> bool:
        """True when submissions carry Internet Archive keys."""
        return self._keys is not None

    def _headers(self) -> dict[str, str]:
        if self._keys is None:
            return dict(_JSON)
        return {**_JSON, "Authorization": self._keys.authorization()}

    async def newest_snapshot(self, url: str) -> str | None:
        """The newest 2xx/3xx snapshot's timestamp, or None; raises if CDX fails (E24)."""
        response = await request_with_retry(
            self._client,
            "GET",
            CDX_URL,
            clock=self._clock,
            params={"url": url, "filter": CDX_STATUS_FILTER, "limit": "-1"},
        )
        return parse_newest_snapshot(response.text)

    async def fetch_snapshot(self, url: str, timestamp: str) -> str:
        """The page as captured at ``timestamp``; raises if it cannot be fetched (E29)."""
        response = await request_with_retry(
            self._client, "GET", snapshot_url(url, timestamp), clock=self._clock
        )
        return response.text

    async def available_slots(self) -> int:
        """Free capture sessions on the account (keys only)."""
        if self._keys is None:
            msg = "the user status needs Internet Archive keys"
            raise RuntimeError(msg)
        stamp = str(int(self._clock.now().timestamp() * 1000))  # defeats a cached reply
        response = await request_with_retry(
            self._client,
            "GET",
            f"{STATUS_URL}/user",
            clock=self._clock,
            params={"_t": stamp},
            headers=self._headers(),
        )
        return UserStatus.model_validate(response.json()).available

    async def submit(self, url: str, *, force_get: bool) -> str | None:
        """Ask SPN2 to capture ``url``; return the job id, or None when anonymous.

        Raises SpnRefused when SPN2 answers with an error status, whether in a 2xx body or
        in a failed response's body (decision 3), httpx.HTTPStatusError for any other failed
        response, and ValueError when a keyed 2xx reply is not JSON.
        """
        fields = {"url": url, "skip_first_archive": "1"}
        if force_get:
            fields["force_get"] = "1"  # a plain file: skip SPN2's HEAD-then-browser logic
        try:
            response = await request_with_retry(
                self._client,
                "POST",
                SAVE_URL,
                clock=self._clock,
                data=fields,
                headers=self._headers(),
            )
        except httpx.HTTPStatusError as exc:
            refusal = _refusal(exc.response)
            if refusal is not None:
                raise refusal from exc
            raise
        refusal = _refusal(response)
        if refusal is not None:
            raise refusal
        if self._keys is None:
            return None  # anonymous: accepted, but there is no job to poll
        reply = SubmitReply.model_validate(response.json())
        if reply.job_id is None:
            raise SpnRefused("error:unknown", "SPN2 accepted the request but returned no job id")
        return reply.job_id

    async def job_status(self, job_id: str) -> JobStatus:
        """The state of a submitted capture job."""
        response = await request_with_retry(
            self._client,
            "GET",
            f"{STATUS_URL}/{job_id}",
            clock=self._clock,
            headers=self._headers(),
        )
        return JobStatus.model_validate(response.json())
```

- [x] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/archive/test_wayback.py -q`
Expected: PASS.

- [x] **Step 6: Run the gate, then commit**

```bash
git add src/sermon_crawler/archive/wayback.py tests/archive/test_wayback.py tests/fixtures/wayback
git commit -m "feat(archive): add the Wayback CDX, snapshot and Save Page Now client"
```

---

> **As built (`f364bb8`):** matches plan. Later changed by `b215814`: `JobStatus.message` accepts a null and is read as empty, and `_headers()` gained a docstring noting keys never reach the shared client. Later changed by `ce90170`: `request_with_retry` takes `idempotent=` and `POST /save` passes `False`, so it is resent only after a failure that guarantees SPN2 never saw it (connect error, connect timeout, pool timeout), not on a read timeout or 5xx; reason: review finding (a lost reply became a second capture job). A 2xx error body without a `status_ext` is a refusal, and `is_wayback_timestamp` validates a job's timestamp.

### Task 4: Capturing one URL: pacing, slots, and the SPN2 verdict

**Files:**

- Create: `src/sermon_crawler/archive/capture.py`
- Modify: `tests/fakes.py` (append `FakeWayback`)
- Test: `tests/archive/test_capture.py`

**Interfaces:**

- Consumes: `WaybackApi`, `SpnRefused`, `JobStatus`, `SAVE_URL` (Task 3); the config constants (Task 2); `RETRY_ATTEMPTS` (M1, 3).
- Produces: `CaptureOutcome(StrEnum)` with members `ARCHIVED`, `SUBMITTED`, `PENDING`, `STATUS_UNKNOWN`, `FAILED`, `TARGET_RATE_LIMITED`, `URL_DAILY_CAP`, `DAILY_CAP`.
- Produces: `CaptureResult(outcome: CaptureOutcome, timestamp: str | None = None, detail: str = "")`.
- Produces: `DAILY_CAP_ERRORS: frozenset[str]` (the three bandwidth-cap strings).
- Produces: `GateClosed(Exception)`.
- Produces: `SubmitGate(wayback: WaybackApi, clock: Clock)` with:
  - `interval: timedelta` (60 s ÷ the per-minute rate);
  - `turn()`, an async context manager. It waits until `interval` after the previous turn ended, then (with keys) until a slot is free, then yields. It raises `GateClosed` once closed.
  - `close() -> None`.
- Produces: `Capturer(wayback: WaybackApi, clock: Clock, gate: SubmitGate)` with `async capture(url: str, *, force_get: bool) -> CaptureResult`. It never raises for a Wayback-side failure.
- Produces (tests): `FakeWayback(clock: FakeClock, *, authenticated: bool = True)`, a scripted `WaybackApi` (its docstring below lists the knobs).

How each SPN2 answer maps to an outcome (spec §5 step 6, §6):

| SPN2 answer | Outcome |
|---|---|
| job `success` | `ARCHIVED` with the job's timestamp |
| anonymous 2xx | `SUBMITTED` |
| job still `pending` 15 min after submission | `PENDING` (E26) |
| status poll fails after retries | `STATUS_UNKNOWN` (decision 4) |
| any `error:max-daily-bandwidth*`, or HTTP 429 from `/save` after retries | `DAILY_CAP` (E27) |
| `error:user-session-limit` | wait for a slot, resubmit; not counted as an attempt (E33) |
| `error:too-many-requests` | wait 20 s, resubmit; 3 attempts, then `TARGET_RATE_LIMITED` (E34) |
| `error:too-many-daily-captures` | `URL_DAILY_CAP` (E35) |
| any other error status, or any other HTTP failure | `FAILED` (E25) |
| gate already closed by a daily cap | `DAILY_CAP` (decision 8) |

- [x] **Step 1: Add `FakeWayback` to `tests/fakes.py`**

Add these imports at the top of `tests/fakes.py` (merge with the existing block):

```python
from sermon_crawler.archive.wayback import SAVE_URL, JobStatus, SpnRefused
```

Append:

```python
class FakeWayback:
    """A WaybackApi with scripted submissions; an unscripted URL is captured at once.

    ``script(url, *steps)`` sets what successive submissions of ``url`` do, the last step
    repeating. Steps:

    - ``"success"``: the job succeeds (and the URL gains a snapshot);
    - ``"pending"``: the job never finishes;
    - ``"status-fails"``: every job-status call raises;
    - ``"error:<...>"``: the job ends in that SPN2 error status, e.g. ``"error:not-found"``;
    - ``"refused:<status_ext>"``: the submission itself is refused with that status;
    - ``"http:<code>"``: the submission fails with that HTTP status after retries;
    - ``"hang"``: the submission never returns.

    Anonymous fakes return no job id, as the real anonymous submit does.
    """

    def __init__(self, clock: FakeClock, *, authenticated: bool = True) -> None:
        self.clock = clock
        self._authenticated = authenticated
        self.snapshots: dict[str, str] = {}  # url -> newest snapshot timestamp
        self.snapshot_html: dict[str, str] = {}  # url -> that snapshot's HTML
        self.live_pages: dict[str, str] = {}  # url -> HTML a successful capture records
        self.cdx_errors: dict[str, Exception] = {}
        self.snapshot_errors: dict[str, Exception] = {}
        self.slots: list[int] = [5]  # successive available counts; the last repeats
        self.slots_error: Exception | None = None
        self.scripts: dict[str, list[str]] = {}
        self.cdx_lookups: list[str] = []
        self.submissions: list[tuple[str, bool, datetime]] = []  # url, force_get, when
        self._jobs: dict[str, tuple[str, str]] = {}  # job id -> (url, step)

    @property
    def authenticated(self) -> bool:
        return self._authenticated

    def script(self, url: str, *steps: str) -> None:
        self.scripts[url] = list(steps)

    def submitted_urls(self) -> list[str]:
        return [url for url, _, _ in self.submissions]

    async def newest_snapshot(self, url: str) -> str | None:
        self.cdx_lookups.append(url)
        await asyncio.sleep(0)
        if url in self.cdx_errors:
            raise self.cdx_errors[url]
        return self.snapshots.get(url)

    async def fetch_snapshot(self, url: str, timestamp: str) -> str:
        await asyncio.sleep(0)
        if url in self.snapshot_errors:
            raise self.snapshot_errors[url]
        return self.snapshot_html.get(url, "")

    async def available_slots(self) -> int:
        await asyncio.sleep(0)
        if self.slots_error is not None:
            raise self.slots_error
        return self.slots.pop(0) if len(self.slots) > 1 else self.slots[0]

    async def submit(self, url: str, *, force_get: bool) -> str | None:
        await asyncio.sleep(0)
        steps = self.scripts.get(url, ["success"])
        step = steps.pop(0) if len(steps) > 1 else steps[0]
        self.submissions.append((url, force_get, self.clock.now()))
        if step == "hang":
            await asyncio.Event().wait()
        if step.startswith("refused:"):
            raise SpnRefused(step.removeprefix("refused:"), "refused by the fake")
        if step.startswith("http:"):
            request = httpx.Request("POST", SAVE_URL)
            response = httpx.Response(int(step.removeprefix("http:")), request=request)
            raise httpx.HTTPStatusError(
                f"HTTP {response.status_code}", request=request, response=response
            )
        if not self._authenticated:
            return None
        job_id = f"job-{len(self.submissions)}"
        self._jobs[job_id] = (url, step)
        return job_id

    async def job_status(self, job_id: str) -> JobStatus:
        await asyncio.sleep(0)
        url, step = self._jobs[job_id]
        if step == "status-fails":
            raise httpx.ReadTimeout("status timed out")
        if step == "pending":
            return JobStatus(status="pending")
        if step.startswith("error:"):
            return JobStatus(status="error", status_ext=step, message="failed in the fake")
        timestamp = self.clock.now().strftime("%Y%m%d%H%M%S")
        self.snapshots[url] = timestamp
        if url in self.live_pages:
            self.snapshot_html[url] = self.live_pages[url]
        return JobStatus(status="success", timestamp=timestamp)
```

- [x] **Step 2: Write the failing tests**

`tests/archive/test_capture.py`:

```python
import asyncio
from datetime import timedelta
from itertools import pairwise

import httpx
import pytest

from sermon_crawler.archive.capture import (
    DAILY_CAP_ERRORS,
    CaptureOutcome,
    Capturer,
    GateClosed,
    SubmitGate,
)
from sermon_crawler.config import (
    CAPTURE_PENDING_TIMEOUT,
    CAPTURE_POLL_SECONDS,
    SLOT_WAIT_SECONDS,
    TARGET_RATE_LIMIT_WAIT_SECONDS,
)
from tests.fakes import FakeClock, FakeWayback

PAGE = "https://grace.example.org/sermons/example-sermon-thirty-six/"


def capturer(wayback: FakeWayback) -> Capturer:
    return Capturer(wayback, wayback.clock, SubmitGate(wayback, wayback.clock))


@pytest.fixture
def wayback() -> FakeWayback:
    return FakeWayback(FakeClock())


async def test_a_successful_job_is_archived_with_its_timestamp(wayback: FakeWayback) -> None:
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.ARCHIVED
    assert result.timestamp == wayback.clock.now().strftime("%Y%m%d%H%M%S")
    assert wayback.submissions == [(PAGE, False, wayback.clock.now())]


async def test_force_get_reaches_the_submission(wayback: FakeWayback) -> None:
    await capturer(wayback).capture("https://cdn.example/1.mp3", force_get=True)
    assert wayback.submissions[0][1] is True


async def test_an_anonymous_capture_is_submitted_unconfirmed() -> None:
    wayback = FakeWayback(FakeClock(), authenticated=False)
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.SUBMITTED


async def test_a_job_pending_for_fifteen_minutes_is_left_pending(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "pending")
    start = wayback.clock.now()
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.PENDING
    assert wayback.clock.now() - start >= CAPTURE_PENDING_TIMEOUT
    assert set(wayback.clock.sleeps) == {CAPTURE_POLL_SECONDS}


async def test_a_failed_status_check_leaves_the_capture_unconfirmed(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "status-fails")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.STATUS_UNKNOWN
    assert "ReadTimeout" in result.detail


async def test_a_job_error_is_a_failure(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "error:invalid-host-resolution")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.FAILED
    assert "error:invalid-host-resolution" in result.detail


@pytest.mark.parametrize("status_ext", sorted(DAILY_CAP_ERRORS))
@pytest.mark.parametrize("prefix", ["", "refused:"])
async def test_every_bandwidth_cap_is_a_daily_cap(
    wayback: FakeWayback, status_ext: str, prefix: str
) -> None:
    wayback.script(PAGE, prefix + status_ext)  # "": the job ends in it; "refused:": refused
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.DAILY_CAP


async def test_http_429_from_save_page_now_is_a_daily_cap(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "http:429")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.DAILY_CAP


async def test_any_other_http_failure_is_a_failure(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "http:502")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.FAILED
    assert "502" in result.detail


async def test_a_session_limit_waits_for_a_free_slot_and_resubmits(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "refused:error:user-session-limit", "success")
    wayback.slots = [5, 0, 0, 3]  # free, then full twice, then free again
    gate = SubmitGate(wayback, wayback.clock)
    result = await Capturer(wayback, wayback.clock, gate).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.ARCHIVED
    assert len(wayback.submissions) == 2
    interval = gate.interval.total_seconds()
    assert wayback.clock.sleeps == [interval, SLOT_WAIT_SECONDS, SLOT_WAIT_SECONDS]


async def test_target_rate_limiting_waits_and_resubmits(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "error:too-many-requests", "success")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.ARCHIVED
    assert wayback.clock.sleeps.count(TARGET_RATE_LIMIT_WAIT_SECONDS) == 1


async def test_target_rate_limiting_fails_after_the_last_attempt(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "error:too-many-requests")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.TARGET_RATE_LIMITED
    assert len(wayback.submissions) == 3
    assert wayback.clock.sleeps.count(TARGET_RATE_LIMIT_WAIT_SECONDS) == 2


async def test_a_session_limit_does_not_spend_the_target_rate_limit_attempts(
    wayback: FakeWayback,
) -> None:
    """E33 refusals are free: two of them, then two E34 refusals, still leave a 3rd attempt."""
    wayback.script(
        PAGE,
        "refused:error:user-session-limit",
        "refused:error:user-session-limit",
        "error:too-many-requests",
        "error:too-many-requests",
        "success",
    )
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.ARCHIVED
    assert len(wayback.submissions) == 5


async def test_a_url_captured_too_often_today_is_a_url_cap(wayback: FakeWayback) -> None:
    wayback.script(PAGE, "error:too-many-daily-captures")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.URL_DAILY_CAP


@pytest.mark.parametrize(("authenticated", "seconds"), [(True, 10.0), (False, 30.0)])
async def test_submissions_are_spaced_to_the_per_minute_rate(
    authenticated: bool, seconds: float
) -> None:
    wayback = FakeWayback(FakeClock(), authenticated=authenticated)
    capture = capturer(wayback)
    for n in range(3):
        await capture.capture(f"{PAGE}{n}", force_get=False)
    times = [at for _, _, at in wayback.submissions]
    assert [b - a for a, b in pairwise(times)] == [timedelta(seconds=seconds)] * 2


async def test_concurrent_captures_never_submit_faster_than_the_rate(
    wayback: FakeWayback,
) -> None:
    capture = capturer(wayback)
    await asyncio.gather(*(capture.capture(f"{PAGE}{n}", force_get=False) for n in range(6)))
    times = sorted(at for _, _, at in wayback.submissions)
    assert all(b - a >= timedelta(seconds=10) for a, b in pairwise(times))


async def test_the_gate_waits_while_no_slot_is_free(wayback: FakeWayback) -> None:
    wayback.slots = [0, 0, 2]
    await capturer(wayback).capture(PAGE, force_get=False)
    assert wayback.clock.sleeps[:2] == [SLOT_WAIT_SECONDS, SLOT_WAIT_SECONDS]


async def test_anonymous_submissions_never_ask_for_slots() -> None:
    wayback = FakeWayback(FakeClock(), authenticated=False)
    wayback.slots_error = AssertionError("anonymous users have no user status")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.SUBMITTED


async def test_a_failed_user_status_does_not_block_the_submission(wayback: FakeWayback) -> None:
    wayback.slots_error = httpx.ReadTimeout("user status timed out")
    result = await capturer(wayback).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.ARCHIVED


async def test_a_closed_gate_refuses_every_later_turn(wayback: FakeWayback) -> None:
    gate = SubmitGate(wayback, wayback.clock)
    gate.close()
    with pytest.raises(GateClosed):
        async with gate.turn():
            pass
    result = await Capturer(wayback, wayback.clock, gate).capture(PAGE, force_get=False)
    assert result.outcome is CaptureOutcome.DAILY_CAP
    assert wayback.submissions == []


async def test_closing_the_gate_releases_a_turn_waiting_for_a_slot(wayback: FakeWayback) -> None:
    wayback.slots = [0]  # the account never frees a slot
    gate = SubmitGate(wayback, wayback.clock)
    capture = asyncio.create_task(
        Capturer(wayback, wayback.clock, gate).capture(PAGE, force_get=False)
    )
    while SLOT_WAIT_SECONDS not in wayback.clock.sleeps:  # the turn is now polling for a slot
        await asyncio.sleep(0)
    gate.close()
    result = await asyncio.wait_for(capture, timeout=5)  # without the fix it polls forever
    assert result.outcome is CaptureOutcome.DAILY_CAP
    assert wayback.submissions == []
```

- [x] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/archive/test_capture.py -q`
Expected: FAIL with `No module named 'sermon_crawler.archive.capture'`.

- [x] **Step 4: Implement `capture.py`**

`src/sermon_crawler/archive/capture.py`:

```python
"""One URL from Save Page Now submission to verdict (spec section 5, step 6, and 5.4)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

import httpx
import structlog

from sermon_crawler.archive.wayback import SpnRefused, WaybackApi
from sermon_crawler.clock import Clock
from sermon_crawler.config import (
    CAPTURE_PENDING_TIMEOUT,
    CAPTURE_POLL_SECONDS,
    RETRY_ATTEMPTS,
    SLOT_WAIT_SECONDS,
    SUBMITS_PER_MINUTE_ANONYMOUS,
    SUBMITS_PER_MINUTE_WITH_KEYS,
    TARGET_RATE_LIMIT_WAIT_SECONDS,
)

log = structlog.get_logger(__name__)

# Daily caps: nothing more can be captured today (spec E27).
DAILY_CAP_ERRORS = frozenset(
    {
        "error:max-daily-bandwidth",
        "error:max-daily-bandwidth-from-ip",
        "error:max-daily-bandwidth-host",
    }
)
SESSION_LIMIT = "error:user-session-limit"  # E33
TARGET_RATE_LIMITED = "error:too-many-requests"  # E34: the target host limits Wayback
URL_DAILY_CAP = "error:too-many-daily-captures"  # E35
# pydantic's ValidationError is a ValueError, so this also covers malformed replies.
_API_ERRORS = (httpx.HTTPError, ValueError)

_Resubmit = Literal["session_limit", "target_rate_limited"]


class CaptureOutcome(StrEnum):
    """How one capture ended, as the archive step sees it."""

    ARCHIVED = "archived"  # the job succeeded
    SUBMITTED = "submitted"  # anonymous: accepted, never confirmed
    PENDING = "pending"  # still running 15 minutes after submission (E26)
    STATUS_UNKNOWN = "status_unknown"  # submitted, but its status could not be read
    FAILED = "failed"  # the job or the submission failed (E25)
    TARGET_RATE_LIMITED = "target_rate_limited"  # E34, after the last attempt
    URL_DAILY_CAP = "url_daily_cap"  # E35
    DAILY_CAP = "daily_cap"  # E27: stop archiving for this run


@dataclass(frozen=True)
class CaptureResult:
    """A capture's outcome, its snapshot timestamp when known, and detail for the logs."""

    outcome: CaptureOutcome
    timestamp: str | None = None
    detail: str = ""


class GateClosed(Exception):
    """A daily cap closed the gate: nothing more is submitted this run (decision 8)."""


class SubmitGate:
    """Lets one submission through at a time, spaced to the per-minute rate (spec 5.4).

    With keys, each turn also waits until the account has a free capture slot (E33), so at
    most ``available`` jobs run at once. The first turn's slot check is the spec's
    start-of-run read of the user status. The other half of ``min(3, available)``, three
    jobs at once, is the caller's: the archive step runs ``ARCHIVE_CONCURRENCY`` workers.
    """

    def __init__(self, wayback: WaybackApi, clock: Clock) -> None:
        per_minute = (
            SUBMITS_PER_MINUTE_WITH_KEYS if wayback.authenticated else SUBMITS_PER_MINUTE_ANONYMOUS
        )
        self.interval = timedelta(minutes=1) / per_minute
        self._wayback = wayback
        self._clock = clock
        self._lock = asyncio.Lock()
        self._next: datetime | None = None
        self._closed = False

    def close(self) -> None:
        """Refuse every later turn: after a daily cap nothing more can be captured today."""
        self._closed = True

    @asynccontextmanager
    async def turn(self) -> AsyncIterator[None]:
        """Wait for this submission's turn; the next one starts ``interval`` after it ends."""
        async with self._lock:
            if self._closed:
                raise GateClosed
            if self._next is not None:
                wait = (self._next - self._clock.now()).total_seconds()
                if wait > 0:
                    await self._clock.sleep(wait)
            if self._wayback.authenticated:
                await self._wait_for_slot()
            if self._closed:
                raise GateClosed
            try:
                yield
            finally:
                self._next = self._clock.now() + self.interval

    async def _wait_for_slot(self) -> None:
        while not self._closed:  # a daily cap while waiting ends the wait; turn() raises
            try:
                available = await self._wayback.available_slots()
            except _API_ERRORS as exc:
                # Not fatal: SPN2 itself refuses a submission that has no free slot (E33).
                log.warning("wayback.user_status_failed", error=type(exc).__name__)
                return
            if available > 0:
                return
            log.info("wayback.waiting_for_slot", seconds=SLOT_WAIT_SECONDS)  # E33
            await self._clock.sleep(SLOT_WAIT_SECONDS)


class Capturer:
    """Captures one URL: submit through the gate, then poll the job until it ends."""

    def __init__(self, wayback: WaybackApi, clock: Clock, gate: SubmitGate) -> None:
        self._wayback = wayback
        self._clock = clock
        self._gate = gate

    async def capture(self, url: str, *, force_get: bool) -> CaptureResult:
        """Capture ``url``. Never raises for a Wayback-side failure."""
        attempt = 1
        while True:
            result = await self._attempt(url, force_get=force_get)
            if isinstance(result, CaptureResult):
                return result
            if result == "session_limit":
                log.info("wayback.session_limit", url=url)  # E33: wait for a slot; no failure
                continue
            if attempt >= RETRY_ATTEMPTS:  # E34, out of attempts
                detail = f"{TARGET_RATE_LIMITED} on all {attempt} attempts"
                return CaptureResult(CaptureOutcome.TARGET_RATE_LIMITED, detail=detail)
            attempt += 1
            log.info("wayback.target_rate_limited", url=url, wait=TARGET_RATE_LIMIT_WAIT_SECONDS)
            await self._clock.sleep(TARGET_RATE_LIMIT_WAIT_SECONDS)

    async def _attempt(self, url: str, *, force_get: bool) -> CaptureResult | _Resubmit:
        try:
            async with self._gate.turn():
                job_id = await self._wayback.submit(url, force_get=force_get)
        except GateClosed:
            return CaptureResult(CaptureOutcome.DAILY_CAP, detail="archiving stopped for today")
        except SpnRefused as exc:
            return _classify(exc.status_ext, exc.message)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 429:  # from SPN2 itself, after retries: an account-level cap (E27)
                return CaptureResult(CaptureOutcome.DAILY_CAP, detail="HTTP 429 from Save Page Now")
            return CaptureResult(
                CaptureOutcome.FAILED, detail=f"Save Page Now answered HTTP {status}"
            )
        except _API_ERRORS as exc:
            return CaptureResult(CaptureOutcome.FAILED, detail=f"{type(exc).__name__}: {exc}")
        if job_id is None:
            return CaptureResult(CaptureOutcome.SUBMITTED)
        return await self._await_job(job_id)

    async def _await_job(self, job_id: str) -> CaptureResult | _Resubmit:
        deadline = self._clock.now() + CAPTURE_PENDING_TIMEOUT
        while True:
            try:
                status = await self._wayback.job_status(job_id)
            except _API_ERRORS as exc:
                detail = f"{type(exc).__name__}: {exc}"
                return CaptureResult(CaptureOutcome.STATUS_UNKNOWN, detail=detail)
            if status.status == "success":
                return CaptureResult(CaptureOutcome.ARCHIVED, timestamp=status.timestamp)
            if status.status == "error":
                return _classify(status.status_ext or "", status.message)
            if self._clock.now() >= deadline:
                detail = f"job {job_id} still pending after {CAPTURE_PENDING_TIMEOUT}"
                return CaptureResult(CaptureOutcome.PENDING, detail=detail)
            await self._clock.sleep(CAPTURE_POLL_SECONDS)


def _classify(status_ext: str, message: str) -> CaptureResult | _Resubmit:
    """Map an SPN2 error status to what the run does about it (spec E25, E27, E33-E35)."""
    detail = f"{status_ext}: {message}" if message else status_ext
    if status_ext in DAILY_CAP_ERRORS:
        return CaptureResult(CaptureOutcome.DAILY_CAP, detail=detail)
    if status_ext == SESSION_LIMIT:
        return "session_limit"
    if status_ext == TARGET_RATE_LIMITED:
        return "target_rate_limited"
    if status_ext == URL_DAILY_CAP:
        return CaptureResult(CaptureOutcome.URL_DAILY_CAP, detail=detail)
    return CaptureResult(
        CaptureOutcome.FAILED, detail=detail or "Save Page Now reported an error"
    )
```

- [x] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/archive/test_capture.py -q`
Expected: PASS.

If `test_a_session_limit_waits_for_a_free_slot_and_resubmits` fails on the sleep list, print `wayback.clock.sleeps`. The expected sequence is: the first turn checks slots (5) and submits, then the job is refused. The second turn waits the 10 s interval, sees 0 twice (sleeping 30 s each time), sees 3, and submits. A successful job needs no poll sleep. Fix the code, not the expectation, unless the code's sequence matches this description and the test is miscounting.

- [x] **Step 6: Run the gate, then commit**

```bash
git add src/sermon_crawler/archive/capture.py tests/archive/test_capture.py tests/fakes.py
git commit -m "feat(archive): capture URLs with pacing, slot waits and SPN2 verdicts"
```

---

> **As built (`2693a31`):** matches plan. Later changed by `d09e4c6`: `session_refusals` now bounds the E33 resubmit loop with a new `SESSION_LIMIT_MAX_RESUBMITS` config constant, and a `"success"` status with no timestamp is treated as `STATUS_UNKNOWN` instead of being recorded. Later changed by `ce90170`: `SubmitGate` and the pending deadline pace on `Clock.monotonic()` instead of `now()`, so an NTP step or a resume from sleep cannot stall the gate for an hour; a transport error is recorded by type only (`_describe`), and an unusable job timestamp is `STATUS_UNKNOWN`; reason: review finding. The `SubmitGate` code above still shows `now()`.

### Task 5: Series listings and the freshness comparison

**Files:**

- Create: `src/sermon_crawler/archive/freshness.py`, `tests/fixtures/wayback/series_snapshot_unparseable.html`
- Modify: `src/sermon_crawler/sources/protocol.py`, `src/sermon_crawler/sources/loud_wordpress.py`, `tests/fakes.py` (`FakeSource`)
- Test: `tests/archive/test_freshness.py`, `tests/sources/test_loud_wordpress.py`

**Interfaces:**

- Consumes: `parse_series_items` and `SeriesItem.url` (M1, `sources/loud_html.py`; URLs are already canonical), `LoudWordPressSource._get` (M1; goes through the site concurrency gate and the retry policy); the `archive` package, `tests/archive/__init__.py`, and the `.importlinter` archive layer (Task 2), so run this task after Task 2.
- Produces: `Freshness(StrEnum)` with `FRESH`, `CHANGED`, `UNPARSEABLE`.
- Produces: `compare_listings(live: frozenset[str], snapshot: frozenset[str]) -> Freshness`. Raises `ValueError` on an empty `live`, because the caller must handle E28 first.
- Produces: `SermonSource.series_listing(series: Series) -> frozenset[str]` (async; raises `httpx.HTTPError`) and `SermonSource.parse_series_listing(html: str) -> frozenset[str]` (spec §4.1).
- Produces (tests): `FakeSource.listings: dict[str, frozenset[str] | BaseException]` keyed by series URL. The default listing is the page URLs of the fake's sermons in that series. `FakeSource.listing_calls: list[str]` records the series URLs read. `FakeSource.parse_series_listing` reads one sermon URL per line, which is the format fake snapshots use.

- [x] **Step 1: Write the failing tests**

`tests/archive/test_freshness.py`:

```python
import pytest

from sermon_crawler.archive.freshness import Freshness, compare_listings

A = "https://grace.example.org/sermons/a/"
B = "https://grace.example.org/sermons/b/"


@pytest.mark.parametrize(
    ("live", "snapshot", "expected"),
    [
        ({A, B}, {A, B}, Freshness.FRESH),
        ({A, B}, {A}, Freshness.CHANGED),  # a sermon was added since the snapshot
        ({A}, {A, B}, Freshness.CHANGED),  # a sermon was removed
        ({A}, {B}, Freshness.CHANGED),
        ({A, B}, set(), Freshness.UNPARSEABLE),  # E30
    ],
)
def test_compare_listings(live: set[str], snapshot: set[str], expected: Freshness) -> None:
    assert compare_listings(frozenset(live), frozenset(snapshot)) is expected


def test_an_empty_live_listing_cannot_be_compared() -> None:
    with pytest.raises(ValueError, match="E28"):
        compare_listings(frozenset(), frozenset({A}))
```

Create `tests/fixtures/wayback/series_snapshot_unparseable.html`. It stands for a snapshot that is not a series page, such as a Wayback error page captured in place of the real one:

```html
<!DOCTYPE html>
<html lang="en">
<head><title>Wayback Machine</title></head>
<body>
<div id="error"><h2>Hrm.</h2><p>The Wayback Machine has not archived that URL.</p></div>
</body>
</html>
```

Append to `tests/sources/test_loud_wordpress.py`. Merge the imports into the existing block: `from pathlib import Path`, and `SERIES_ONE` from `tests.factories`.

```python
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


async def test_series_listing_reads_the_live_series_page() -> None:
    site = standard_site()
    async with site.client() as client:
        source = LoudWordPressSource(CHURCH, client, FakeClock())
        listing = await source.series_listing(SERIES_ONE)
    assert listing == frozenset(
        {f"{BASE}/sermons/example-sermon-thirty-six/", f"{BASE}/sermons/example-sermon-twenty/"}
    )


async def test_a_failed_live_series_page_raises() -> None:
    site = standard_site()
    site.fail(SERIES_ONE.url, 404)
    async with site.client() as client:
        source = LoudWordPressSource(CHURCH, client, FakeClock())
        with pytest.raises(httpx.HTTPStatusError):
            await source.series_listing(SERIES_ONE)


async def test_parse_series_listing_reads_a_captured_series_page() -> None:
    html = (FIXTURES / "grace_fellowship" / "series_example_series_one.html").read_text(encoding="utf-8")
    async with httpx.AsyncClient() as client:
        listing = LoudWordPressSource(CHURCH, client, FakeClock()).parse_series_listing(html)
    assert f"{BASE}/sermons/example-sermon-thirty-six/" in listing
    assert listing == frozenset(item.url for item in loud_html.parse_series_items(html))


async def test_a_page_that_is_not_a_series_page_lists_nothing() -> None:
    html = (FIXTURES / "wayback" / "series_snapshot_unparseable.html").read_text(encoding="utf-8")
    async with httpx.AsyncClient() as client:
        source = LoudWordPressSource(CHURCH, client, FakeClock())
        assert source.parse_series_listing(html) == frozenset()
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/archive/test_freshness.py tests/sources/test_loud_wordpress.py -q`
Expected: FAIL with `No module named 'sermon_crawler.archive.freshness'` and `'LoudWordPressSource' object has no attribute 'series_listing'`.

- [x] **Step 3: Implement `freshness.py`**

`src/sermon_crawler/archive/freshness.py`:

```python
"""Is a series page's newest snapshot still current? (spec section 5, step 6)."""

from __future__ import annotations

from enum import StrEnum


class Freshness(StrEnum):
    """What comparing a series page's live listing with its newest snapshot shows."""

    FRESH = "fresh"  # the same sermons: no new save
    CHANGED = "changed"  # sermons were added or removed: save again
    UNPARSEABLE = "unparseable"  # the snapshot lists nothing: treat it as out of date (E30)


def compare_listings(live: frozenset[str], snapshot: frozenset[str]) -> Freshness:
    """Compare the sermon URLs a series page lists live and in its snapshot.

    ``live`` must not be empty: an empty live listing means the site's markup changed and
    the comparison would be meaningless (E28), so the caller reports it instead.
    """
    if not live:
        msg = "an empty live listing cannot be compared (spec E28)"
        raise ValueError(msg)
    if not snapshot:
        return Freshness.UNPARSEABLE
    return Freshness.FRESH if live == snapshot else Freshness.CHANGED
```

- [x] **Step 4: Add the methods to the protocol and the Loud source**

In `src/sermon_crawler/sources/protocol.py`, change the `domain.sermon` import to `from sermon_crawler.domain.sermon import Series, Sermon`. Replace the `SermonSource` class docstring with `"""Reads one church's sermons."""`, then append these methods after `resolve_audio_url`:

```python
    async def series_listing(self, series: Series) -> frozenset[str]:
        """The sermon page URLs the live series page lists; raises httpx.HTTPError."""
        ...

    def parse_series_listing(self, html: str) -> frozenset[str]:
        """The sermon page URLs a series page's HTML lists (used on Wayback snapshots)."""
        ...
```

In `src/sermon_crawler/sources/loud_wordpress.py`, add to `LoudWordPressSource` after `resolve_audio_url`:

```python
    async def series_listing(self, series: Series) -> frozenset[str]:
        """The sermon page URLs the live series page lists (spec section 5, step 6)."""
        response = await self._get(series.url)
        return self.parse_series_listing(response.text)

    def parse_series_listing(self, html: str) -> frozenset[str]:
        """The canonical sermon URLs on a series page, live or from a snapshot."""
        return frozenset(item.url for item in parse_series_items(html))
```

- [x] **Step 5: Teach `FakeSource` the new methods**

In `tests/fakes.py`, change the `domain.sermon` import to `from sermon_crawler.domain.sermon import Series, Sermon`. In `FakeSource.__init__`, add after `self.resolved: list[int] = []`:

```python
        self.listings: dict[str, frozenset[str] | BaseException] = {}
        self.listing_calls: list[str] = []
```

Add these methods to `FakeSource`, after `resolve_audio_url`:

```python
    async def series_listing(self, series: Series) -> frozenset[str]:
        self.listing_calls.append(series.url)
        value = self.listings.get(series.url)
        if isinstance(value, BaseException):
            raise value
        if value is not None:
            return value
        return frozenset(s.page_url for s in self.sermons if s.series.url == series.url)

    def parse_series_listing(self, html: str) -> frozenset[str]:
        """Fake snapshots list one sermon URL per line."""
        return frozenset(line.strip() for line in html.splitlines() if line.strip())
```

- [x] **Step 6: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/archive tests/sources -q`
Expected: PASS. mypy (in the gate) now checks that `LoudWordPressSource` and `FakeSource` both satisfy the extended `SermonSource` protocol wherever they are passed as one.

- [x] **Step 7: Run the gate, then commit**

```bash
git add src/sermon_crawler/archive/freshness.py src/sermon_crawler/sources tests/archive/test_freshness.py tests/sources/test_loud_wordpress.py tests/fixtures/wayback/series_snapshot_unparseable.html tests/fakes.py
git commit -m "feat(sources): list series pages for Wayback freshness checks"
```

---

> **As built (`dfbef7e`):** matches plan. Later changed by `0caaf6a`: the live-series-page test pins the six expected sermon URLs explicitly instead of delegating to `parse_series_items`, and a test is added for a live series page that parses to nothing.

### Task 6: The archive step for sermon pages and mp3s

**Files:**

- Create: `src/sermon_crawler/app/archiving.py`
- Modify: `src/sermon_crawler/app/context.py`, `src/sermon_crawler/app/summary.py`, `src/sermon_crawler/app/run.py`
- Modify tests: `tests/app/conftest.py`, `tests/app/test_summary.py`, `tests/app/test_context.py`, `tests/fitness/test_error_rows_have_tests.py`
- Test: `tests/app/test_run_archive.py`

**Interfaces:**

- Consumes: `Capturer`, `SubmitGate`, `CaptureOutcome`, `CaptureResult` (Task 4); `WaybackApi`, `CdxUnreadable` (Task 3); `Ledger.archive_record`, `Ledger.record_archive`, `ArchiveStatus` (Task 1); `ARCHIVE_CONCURRENCY` (Task 2); M1's `RunContext`, `Resolution`, `RunLog`, `download_step`, `index_step`.
- Produces: `FetchOptions.archive: bool = False` and `FetchOptions.archive_only: bool = False`. `__post_init__` raises `ValueError` if `archive_only` is set together with `index`, or without `archive`.
- Produces: `Deps.wayback: WaybackApi | None = None`.
- Produces: `RunContext.archive_capped: bool = False` and `RunContext.capture_slots: int | None = None`.
- Produces: `Counters.archived`, `.already_archived`, `.archive_submitted`, `.archive_deferred` (ints, default 0, in that order after `no_audio`).
- Produces: `render_summary(counters, log, index_written, *, capture_slots: int | None = None, archive_capped: bool = False) -> list[str]`.
- Produces: `Kind` (enum: `PAGE`, `AUDIO`), `ArchiveJob(kind: Kind, url: str, sermon_id: int | None)`, `plan_jobs(sermons, resolutions) -> list[ArchiveJob]`, `async archive_step(ctx, sermons, resolutions) -> None`.
- Log kinds this task writes (stage `archive`): errors `cdx_failed` (E24), `capture_failed` (E25), `daily_cap` (E27), `target_rate_limited` (E34), `capture_status_unknown` (decision 4), and an exception's type name (E32); warnings `capture_pending` (E26) and `url_capture_cap` (E35).
- Produces (tests): `Harness.wayback: FakeWayback`; `Harness.run(..., archive=False, archive_only=False, wayback=None)` (`archive_only=True` implies `archive=True`; `wayback` overrides the fake); `RunOutcome.counts() -> dict[str, int]`, which parses the summary line, e.g. `counts()["already archived"]`.

Series pages are added in Task 7. Assertions in this task's tests filter on page and mp3 URLs, so they still hold once a series page joins the queue.

- [x] **Step 1: Extend the run harness**

In `tests/app/conftest.py`:

1. Add imports (merge with the existing block): `from sermon_crawler.archive.wayback import WaybackApi`, and `FakeWayback` from `tests.fakes`.
2. Add this method to `RunOutcome`:

   ```python
       def counts(self) -> dict[str, int]:
           """The summary line's counts by name, e.g. ``counts()["already archived"]``."""
           line = next(text for text in self.output.splitlines() if text.startswith("Summary: "))
           pairs = (item.rsplit(" ", 1) for item in line.removeprefix("Summary: ").split(", "))
           return {name: int(value) for name, value in pairs}
   ```

3. Add a field and `__post_init__` to `Harness`:

   ```python
       wayback: FakeWayback = field(init=False)

       def __post_init__(self) -> None:
           self.wayback = FakeWayback(self.clock)
   ```

4. Give `Harness.run` three more keyword parameters, after `max_path`: `archive: bool = False`, `archive_only: bool = False`, `wayback: WaybackApi | None = None`. Pass `archive=archive or archive_only, archive_only=archive_only` to `FetchOptions`, and `wayback=self.wayback if wayback is None else wayback` to `Deps`.

- [x] **Step 2: Write the failing tests**

`tests/app/test_run_archive.py`:

```python
import asyncio
import datetime as dt
from datetime import timedelta

import httpx
import pytest

from sermon_crawler.app.context import ExitCode
from sermon_crawler.archive.credentials import IaKeys
from sermon_crawler.archive.wayback import CdxUnreadable, Wayback
from sermon_crawler.config import (
    SLOT_WAIT_SECONDS,
    SUBMITS_PER_MINUTE_ANONYMOUS,
    SUBMITS_PER_MINUTE_WITH_KEYS,
    TARGET_RATE_LIMIT_WAIT_SECONDS,
)
from sermon_crawler.domain.sermon import Sermon
from sermon_crawler.sources.protocol import NoAudio
from sermon_crawler.storage.ledger import ArchiveStatus, Ledger
from tests.app.conftest import Harness
from tests.factories import make_sermon
from tests.fakes import START, FakeSource, FakeWayback, audio_url_for

LIGHT = make_sermon()
OTHER = make_sermon(id=2, slug="other", title="Other", date=dt.date(2025, 9, 21), position=6)
LIGHT_MP3 = audio_url_for(LIGHT.id)
OTHER_MP3 = audio_url_for(OTHER.id)
PAGES = {LIGHT.page_url, OTHER.page_url}
MP3S = {LIGHT_MP3, OTHER_MP3}
SECRET = "s3cr3t-value"


def numbered(count: int) -> list[Sermon]:
    return [make_sermon(id=n, slug=f"s{n}", title=f"T{n}", position=n) for n in range(1, count + 1)]


def status_of(harness: Harness, url: str) -> str | None:
    with Ledger(harness.state / "state.db") as ledger:
        record = ledger.archive_record(url)
    return None if record is None else record.status


def record(harness: Harness, url: str, status: ArchiveStatus) -> None:
    with Ledger(harness.state / "state.db") as ledger:
        ledger.record_archive(url, status=status, snapshot_timestamp=None, checked_at=START)


def entries_of_kind(harness: Harness, kind: str) -> list[dict[str, object]]:
    return [entry for entry in harness.entries("errors") if entry["kind"] == kind]


async def test_archives_every_sermon_page_and_mp3_pages_first(harness: Harness) -> None:
    outcome = await harness.run(FakeSource([LIGHT, OTHER]), archive=True)
    assert outcome.code is ExitCode.OK
    submitted = [url for url in harness.wayback.submitted_urls() if url in PAGES | MP3S]
    assert set(submitted[:2]) == PAGES
    assert set(submitted[2:]) == MP3S
    force_get = {url: flag for url, flag, _ in harness.wayback.submissions}
    assert {url: force_get[url] for url in PAGES} == dict.fromkeys(PAGES, False)
    assert {url: force_get[url] for url in MP3S} == dict.fromkeys(MP3S, True)
    assert all(status_of(harness, url) == "archived" for url in PAGES | MP3S)
    assert outcome.counts()["archived"] == 4
    assert outcome.counts()["downloaded"] == 2  # the download step ran alongside


async def test_a_url_archived_in_the_ledger_is_skipped_without_a_cdx_lookup(
    harness: Harness,
) -> None:
    record(harness, LIGHT.page_url, "archived")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert LIGHT.page_url not in harness.wayback.cdx_lookups
    assert LIGHT.page_url not in harness.wayback.submitted_urls()
    assert outcome.counts()["already archived"] == 1


@pytest.mark.parametrize("status", ["submitted", "failed"])
async def test_submitted_and_failed_urls_are_rechecked_against_cdx(
    harness: Harness, status: ArchiveStatus
) -> None:
    record(harness, LIGHT.page_url, status)
    harness.wayback.snapshots[LIGHT.page_url] = "20261001090000"
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert LIGHT.page_url in harness.wayback.cdx_lookups
    assert LIGHT.page_url not in harness.wayback.submitted_urls()
    assert status_of(harness, LIGHT.page_url) == "archived"
    assert outcome.code is ExitCode.OK


async def test_a_url_with_a_snapshot_is_recorded_archived_and_not_submitted(
    harness: Harness,
) -> None:
    harness.wayback.snapshots[LIGHT_MP3] = "20250101000000"
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert LIGHT_MP3 not in harness.wayback.submitted_urls()
    with Ledger(harness.state / "state.db") as ledger:
        saved = ledger.archive_record(LIGHT_MP3)
    assert saved is not None
    assert (saved.status, saved.snapshot_timestamp) == ("archived", "20250101000000")
    assert outcome.counts()["already archived"] == 1


async def test_a_second_identical_run_looks_up_and_submits_no_page_or_mp3(
    harness: Harness,
) -> None:
    source = FakeSource([LIGHT, OTHER])
    await harness.run(source, archive=True)
    lookups, submissions = len(harness.wayback.cdx_lookups), len(harness.wayback.submissions)
    second = await harness.run(source, archive=True)
    assert second.code is ExitCode.OK
    touched = set(harness.wayback.cdx_lookups[lookups:])
    touched |= set(harness.wayback.submitted_urls()[submissions:])
    assert not touched & (PAGES | MP3S)
    assert second.counts()["already archived"] == 4


async def test_each_url_is_archived_once_per_run(harness: Harness) -> None:
    source = FakeSource([LIGHT, OTHER], audio={OTHER.id: LIGHT_MP3})  # one mp3, two sermons
    await harness.run(source, archive_only=True)
    assert harness.wayback.submitted_urls().count(LIGHT_MP3) == 1


async def test_pages_are_archived_whatever_their_resolve_outcome(harness: Harness) -> None:
    source = FakeSource(
        [LIGHT, OTHER],
        audio={LIGHT.id: NoAudio("no audio"), OTHER.id: httpx.ConnectError("site down")},
    )
    outcome = await harness.run(source, archive_only=True)
    submitted = set(harness.wayback.submitted_urls())
    assert submitted >= PAGES
    assert not submitted & MP3S
    assert outcome.code is ExitCode.ERRORS  # the failed resolve is E15, not an archive error


@pytest.mark.parametrize(
    ("authenticated", "per_minute"),
    [(True, SUBMITS_PER_MINUTE_WITH_KEYS), (False, SUBMITS_PER_MINUTE_ANONYMOUS)],
)
async def test_submissions_never_exceed_the_per_minute_rate(
    harness: Harness, authenticated: bool, per_minute: int
) -> None:
    harness.wayback = FakeWayback(harness.clock, authenticated=authenticated)
    await harness.run(FakeSource(numbered(8)), archive_only=True)
    times = sorted(at for _, _, at in harness.wayback.submissions)
    assert len(times) >= 16
    # Any per_minute + 1 consecutive submissions span at least a minute.
    pairs = zip(times, times[per_minute:], strict=False)
    assert all(later - earlier >= timedelta(minutes=1) for earlier, later in pairs)


async def test_the_summary_shows_free_capture_slots_with_keys(harness: Harness) -> None:
    harness.wayback.slots = [7]
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert "Capture slots available: 7" in outcome.output


async def test_an_anonymous_capture_is_recorded_submitted(harness: Harness) -> None:
    harness.wayback = FakeWayback(harness.clock, authenticated=False)
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, LIGHT.page_url) == "submitted"
    assert outcome.counts()["archive submitted"] == 2  # the page and its mp3
    assert "Capture slots" not in outcome.output
    assert outcome.code is ExitCode.OK


@pytest.mark.parametrize(
    "failure", [httpx.ReadTimeout("CDX timed out"), CdxUnreadable("not a CDX record")]
)
async def test_e24_cdx_failure_does_not_submit(harness: Harness, failure: Exception) -> None:
    harness.wayback.cdx_errors[LIGHT.page_url] = failure
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert LIGHT.page_url not in harness.wayback.submitted_urls()
    assert status_of(harness, LIGHT.page_url) is None
    [entry] = entries_of_kind(harness, "cdx_failed")
    assert entry["url"] == LIGHT.page_url
    assert outcome.code is ExitCode.ERRORS


async def test_e25_a_failed_capture_is_recorded_failed_and_logged(harness: Harness) -> None:
    harness.wayback.script(LIGHT.page_url, "error:invalid-host-resolution")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, LIGHT.page_url) == "failed"
    [entry] = entries_of_kind(harness, "capture_failed")
    assert "error:invalid-host-resolution" in str(entry["message"])
    assert outcome.code is ExitCode.ERRORS


async def test_e25_an_anonymous_submit_answered_non_2xx_is_failed(harness: Harness) -> None:
    harness.wayback = FakeWayback(harness.clock, authenticated=False)
    harness.wayback.script(LIGHT.page_url, "http:403")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, LIGHT.page_url) == "failed"
    assert len(entries_of_kind(harness, "capture_failed")) == 1
    assert outcome.code is ExitCode.ERRORS


async def test_e26_a_capture_pending_after_fifteen_minutes_is_recorded_submitted(
    harness: Harness,
) -> None:
    harness.wayback.script(LIGHT.page_url, "pending")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, LIGHT.page_url) == "submitted"
    assert "capture_pending" in harness.kinds("warnings")
    assert outcome.code is ExitCode.OK


async def test_decision_4_an_unreadable_job_status_is_recorded_submitted_and_logged(
    harness: Harness,
) -> None:
    harness.wayback.script(LIGHT.page_url, "status-fails")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, LIGHT.page_url) == "submitted"  # the next run re-checks it
    [entry] = entries_of_kind(harness, "capture_status_unknown")
    assert "ReadTimeout" in str(entry["message"])
    assert outcome.counts()["archive submitted"] == 1
    assert outcome.code is ExitCode.ERRORS


@pytest.mark.parametrize("step", ["refused:error:max-daily-bandwidth", "http:429"])
async def test_e27_a_daily_cap_stops_archiving_and_defers_the_remaining_mp3s(
    harness: Harness, step: str
) -> None:
    sermons = numbered(3)
    first_mp3 = audio_url_for(1)
    harness.wayback.script(first_mp3, step)
    outcome = await harness.run(FakeSource(sermons), archive_only=True)
    submitted = harness.wayback.submitted_urls()
    assert {sermon.page_url for sermon in sermons} <= set(submitted)  # pages went first
    assert [url for url in submitted if url.endswith(".mp3")] == [first_mp3]
    assert harness.kinds("errors") == ["daily_cap"]  # logged once
    # All three mp3s were in flight when the cap hit: the two queued behind the first at the
    # gate each get DAILY_CAP too, so every one of the 3 deferrals is counted by _daily_cap,
    # not by run()'s count of jobs never started.
    assert [url for url in harness.wayback.cdx_lookups if url.endswith(".mp3")] == [
        audio_url_for(sermon.id) for sermon in sermons
    ]
    assert outcome.counts()["archive deferred"] == 3
    assert all(status_of(harness, audio_url_for(sermon.id)) is None for sermon in sermons)
    assert "Daily archive cap reached; 3 URLs deferred to the next run." in outcome.output
    assert outcome.code is ExitCode.ERRORS


async def test_e32_an_unexpected_archive_error_is_logged_and_the_rest_continue(
    harness: Harness,
) -> None:
    harness.wayback.cdx_errors[LIGHT.page_url] = RuntimeError("boom")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    [entry] = entries_of_kind(harness, "RuntimeError")
    assert "Traceback" in str(entry["traceback"])
    assert LIGHT_MP3 in harness.wayback.submitted_urls()
    assert outcome.code is ExitCode.ERRORS


async def test_e33_no_free_slot_waits_then_submits_without_an_error(harness: Harness) -> None:
    harness.wayback.slots = [0, 0, 5]
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert harness.clock.sleeps.count(SLOT_WAIT_SECONDS) == 2
    assert status_of(harness, LIGHT.page_url) == "archived"
    assert harness.entries("errors") == []
    assert outcome.code is ExitCode.OK


async def test_e33_a_session_limit_refusal_resubmits_without_an_error(harness: Harness) -> None:
    harness.wayback.script(LIGHT.page_url, "refused:error:user-session-limit", "success")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert harness.wayback.submitted_urls().count(LIGHT.page_url) == 2
    assert status_of(harness, LIGHT.page_url) == "archived"
    assert harness.entries("errors") == []
    assert outcome.code is ExitCode.OK


async def test_e34_a_rate_limited_target_is_resubmitted_then_failed(harness: Harness) -> None:
    harness.wayback.script(LIGHT.page_url, "error:too-many-requests")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert harness.wayback.submitted_urls().count(LIGHT.page_url) == 3
    assert harness.clock.sleeps.count(TARGET_RATE_LIMIT_WAIT_SECONDS) == 2
    assert status_of(harness, LIGHT.page_url) == "failed"
    assert len(entries_of_kind(harness, "target_rate_limited")) == 1
    assert outcome.code is ExitCode.ERRORS


async def test_e35_a_url_capture_cap_is_recorded_failed_with_a_warning(harness: Harness) -> None:
    harness.wayback.script(LIGHT.page_url, "error:too-many-daily-captures")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert status_of(harness, LIGHT.page_url) == "failed"
    assert "url_capture_cap" in harness.kinds("warnings")
    assert harness.entries("errors") == []
    assert outcome.code is ExitCode.OK


@pytest.mark.parametrize(
    ("archive", "index", "archive_only", "dry_run", "downloads", "indexes", "archives"),
    [
        (False, False, False, False, True, False, False),  # --no-archive
        (True, False, False, False, True, False, True),  # (no flags)
        (True, True, False, False, False, True, True),  # --index
        (False, True, False, False, False, True, False),  # --index --no-archive
        (True, False, True, False, False, False, True),  # --archive-only
        (True, False, False, True, False, False, False),  # --dry-run
        (True, False, True, True, False, False, False),  # --archive-only --dry-run
    ],
)
async def test_each_mode_downloads_indexes_and_archives_what_the_table_says(
    harness: Harness,
    archive: bool,
    index: bool,
    archive_only: bool,
    dry_run: bool,
    downloads: bool,
    indexes: bool,
    archives: bool,
) -> None:
    await harness.run(
        FakeSource([LIGHT]),
        archive=archive,
        index=index,
        archive_only=archive_only,
        dry_run=dry_run,
    )
    assert bool(harness.server.requests) is downloads
    assert (harness.church_dir / "index.csv").exists() is indexes
    assert bool(harness.wayback.submissions) is archives


async def test_ctrl_c_mid_capture_records_nothing_and_releases_the_lock(harness: Harness) -> None:
    harness.wayback.script(LIGHT.page_url, "hang")
    run = asyncio.create_task(harness.run(FakeSource([LIGHT]), archive_only=True))
    for _ in range(1000):
        if harness.wayback.submissions:
            break
        await asyncio.sleep(0)
    assert harness.wayback.submissions, "the capture never started"
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert not (harness.state / "lock").exists()
    assert status_of(harness, LIGHT.page_url) is None


async def test_the_ia_secret_never_reaches_the_logs_or_the_output(
    harness: Harness, capsys: pytest.CaptureFixture[str]
) -> None:
    def archive_org(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/cdx/"):
            return httpx.Response(200, text="")  # no snapshot, so every URL is submitted
        return httpx.Response(502, text="Bad Gateway")  # user status and submit both fail

    async with httpx.AsyncClient(transport=httpx.MockTransport(archive_org)) as client:
        wayback = Wayback(client, harness.clock, IaKeys("acc355", SECRET))
        outcome = await harness.run(FakeSource([LIGHT]), archive_only=True, wayback=wayback)
    assert outcome.code is ExitCode.ERRORS  # each submission failed (E25)
    logs = "".join(
        path.read_text(encoding="utf-8") for path in (harness.state / "runs").rglob("*.jsonl")
    )
    console = capsys.readouterr()
    assert SECRET not in logs + outcome.output + console.out + console.err
```

Append to `tests/app/test_context.py` (merge imports: `pytest`, `FetchOptions` from `sermon_crawler.app.context`, `CHURCH` from `tests.factories`):

```python
@pytest.mark.parametrize(
    ("archive", "index"),
    [(True, True), (False, False)],  # with --index; without archiving
)
def test_archive_only_needs_archiving_on_and_index_off(archive: bool, index: bool) -> None:
    with pytest.raises(ValueError, match="archive_only"):
        FetchOptions(church=CHURCH, archive=archive, archive_only=True, index=index)


def test_options_built_in_code_do_not_archive_unless_asked() -> None:
    options = FetchOptions(church=CHURCH)
    assert (options.archive, options.archive_only) == (False, False)
```

In `tests/app/test_summary.py`, change the expected first line to:

```python
    assert lines[0] == (
        "Summary: matched 3, downloaded 2, renamed 0, adopted 0, skipped 0, indexed 0, "
        "no audio 1, archived 0, already archived 0, archive submitted 0, archive deferred 0, "
        "warnings 1, errors 0"
    )
```

and append:

```python
def test_summary_shows_capture_slots_and_a_daily_cap(tmp_path: Path) -> None:
    log = RunLog(tmp_path / "run", "grace-fellowship", FakeClock())
    lines = render_summary(
        Counters(archive_deferred=4), log, None, capture_slots=2, archive_capped=True
    )
    assert "Capture slots available: 2" in lines
    assert "Daily archive cap reached; 4 URLs deferred to the next run." in lines


def test_summary_leaves_out_archive_lines_when_there_is_nothing_to_say(tmp_path: Path) -> None:
    log = RunLog(tmp_path / "run", "grace-fellowship", FakeClock())
    lines = render_summary(Counters(), log, None)
    assert not any(line.startswith(("Capture slots", "Daily archive cap")) for line in lines)
```

In `tests/fitness/test_error_rows_have_tests.py`, this task lands tests for E24–E27 and E33–E35, so change the pending set to:

```python
PENDING_ARCHIVE_ROWS = frozenset({28, 29, 30})
```

- [x] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/app -q`
Expected: FAIL. `harness.run` rejects `archive_only` (FetchOptions has no such field), and `render_summary` rejects `capture_slots`.

- [x] **Step 4: Extend the context and the summary**

In `src/sermon_crawler/app/context.py`:

1. Add `from sermon_crawler.archive.wayback import WaybackApi` to the imports.
2. Replace `FetchOptions` with:

   ```python
   @dataclass(frozen=True)
   class FetchOptions:
       """What the user asked for.

       ``archive`` defaults to False, so options built in code archive only when asked; the
       CLI turns it on unless ``--no-archive`` is given (spec section 5).
       """

       church: Church
       sermon_filter: SermonFilter = field(default_factory=SermonFilter)
       out_dir: Path = Path("sermons")
       refresh: bool = False
       dry_run: bool = False
       index: bool = False
       archive: bool = False
       archive_only: bool = False

       def __post_init__(self) -> None:
           if self.archive_only and (self.index or not self.archive):
               msg = "archive_only needs archive on and index off (spec section 5, E1)"
               raise ValueError(msg)
   ```

3. Add `wayback: WaybackApi | None = None` as the last field of `Deps`.
4. Add these fields to `RunContext`, after `index_written`:

```python
    archive_capped: bool = False
    capture_slots: int | None = None
```

In `src/sermon_crawler/app/summary.py`:

1. Change the `Counters` docstring's first line to `"""What a run did.` and add these fields after `no_audio`:

   ```python
       archived: int = 0
       already_archived: int = 0
       archive_submitted: int = 0  # accepted but unconfirmed: anonymous, pending, or unknown
       archive_deferred: int = 0
   ```

2. Replace `render_summary` with:

```python
def render_summary(
    counters: Counters,
    log: RunLog,
    index_written: Path | None,
    *,
    capture_slots: int | None = None,
    archive_capped: bool = False,
) -> list[str]:
    """Summary lines: one line of counts, the archive state, then what was written."""
    counts = ", ".join(
        f"{name.replace('_', ' ')} {value}" for name, value in asdict(counters).items()
    )
    lines = [f"Summary: {counts}, warnings {log.warning_count}, errors {log.error_count}"]
    if capture_slots is not None:
        lines.append(f"Capture slots available: {capture_slots}")
    if archive_capped:
        lines.append(
            f"Daily archive cap reached; {counters.archive_deferred} URLs deferred to the "
            "next run."
        )
    if index_written is not None:
        lines.append(f"Index: {index_written}")
    if log.warnings_path.exists():
        lines.append(f"Warning log: {log.warnings_path}")
    if log.errors_path.exists():
        lines.append(f"Error log: {log.errors_path}")
    return lines
```

- [x] **Step 5: Implement the archive step**

`src/sermon_crawler/app/archiving.py`:

```python
"""Step 6: save sermon pages and mp3s to the Wayback Machine (spec section 5)."""

from __future__ import annotations

import asyncio
import traceback
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

import httpx

from sermon_crawler.app.context import Resolution, RunContext
from sermon_crawler.archive.capture import CaptureOutcome, Capturer, CaptureResult, SubmitGate
from sermon_crawler.archive.wayback import CdxUnreadable, WaybackApi
from sermon_crawler.config import ARCHIVE_CONCURRENCY
from sermon_crawler.domain.sermon import Sermon, SermonKey
from sermon_crawler.storage.ledger import ArchiveStatus, Ledger

STAGE = "archive"


class Kind(Enum):
    """What an archived URL is. Archived kind by kind in this order (spec section 5, step 6)."""

    PAGE = "page"
    AUDIO = "audio"


@dataclass(frozen=True)
class ArchiveJob:
    """One URL to archive; ``sermon_id`` labels its log entries."""

    kind: Kind
    url: str
    sermon_id: int | None


def plan_jobs(
    sermons: Sequence[Sermon], resolutions: Mapping[SermonKey, Resolution]
) -> list[ArchiveJob]:
    """Every URL the run archives, each once: sermon pages first, mp3s last.

    Pages go first so a daily bandwidth cap (E27) defers only audio, never the small pages.
    """
    jobs: list[ArchiveJob] = []
    seen: set[str] = set()

    def add(job: ArchiveJob) -> None:
        if job.url not in seen:
            seen.add(job.url)
            jobs.append(job)

    for sermon in sermons:
        add(ArchiveJob(Kind.PAGE, sermon.page_url, sermon.id))
    for sermon in sermons:
        resolution = resolutions[sermon.key]
        if resolution.status == "ok" and resolution.audio_url is not None:
            add(ArchiveJob(Kind.AUDIO, resolution.audio_url, sermon.id))
    return jobs


async def archive_step(
    ctx: RunContext, sermons: Sequence[Sermon], resolutions: Mapping[SermonKey, Resolution]
) -> None:
    """Archive every planned URL; failures are logged, never raised.

    The step opens its own ledger connection. It runs alongside the download step in the
    same thread, and every ledger write is one committed statement with no ``await``
    inside it, so the two connections never hold conflicting locks.
    """
    wayback = ctx.deps.wayback
    if wayback is None:
        msg = "archiving needs Deps.wayback"
        raise ValueError(msg)
    jobs = plan_jobs(sermons, resolutions)
    if jobs:
        gate = SubmitGate(wayback, ctx.deps.clock)
        capturer = Capturer(wayback, ctx.deps.clock, gate)
        with Ledger(ctx.paths.ledger) as ledger:
            await _Archiver(ctx, wayback, ledger, gate, capturer).run(jobs)
    if wayback.authenticated:
        try:
            ctx.capture_slots = await wayback.available_slots()
        except (httpx.HTTPError, ValueError):
            ctx.capture_slots = None  # the summary leaves the line out


class _Archiver:
    """Works through the queue with ``ARCHIVE_CONCURRENCY`` workers."""

    def __init__(
        self,
        ctx: RunContext,
        wayback: WaybackApi,
        ledger: Ledger,
        gate: SubmitGate,
        capturer: Capturer,
    ) -> None:
        self.ctx = ctx
        self.wayback = wayback
        self.ledger = ledger
        self.gate = gate
        self.capturer = capturer
        self.capped = False

    async def run(self, jobs: Sequence[ArchiveJob]) -> None:
        """Archive each ``Kind`` in turn, finishing one kind before the next starts.

        Queue order alone cannot order submissions: a job with more awaits before the
        gate (a series page reads its live listing first) loses the race to a job taken
        after it. Draining kind by kind makes the spec's order structural, at the cost of
        idle workers while a kind's last captures finish.
        """
        queues = {kind: deque(job for job in jobs if job.kind is kind) for kind in Kind}

        async def worker(queue: deque[ArchiveJob]) -> None:
            while queue and not self.capped:
                await self._guarded(queue.popleft())

        for queue in queues.values():
            if self.capped:
                break
            await asyncio.gather(*(worker(queue) for _ in range(ARCHIVE_CONCURRENCY)))
        # never started: the cap was hit
        self.ctx.counters.archive_deferred += sum(len(queue) for queue in queues.values())

    async def _guarded(self, job: ArchiveJob) -> None:
        try:
            await self._archive(job)
        except Exception as exc:  # E32
            self.ctx.log.error(
                STAGE,
                type(exc).__name__,
                str(exc) or type(exc).__name__,
                sermon_id=job.sermon_id,
                url=job.url,
                traceback=traceback.format_exc(),
            )

    async def _archive(self, job: ArchiveJob) -> None:
        previous = self.ledger.archive_record(job.url)
        if previous is not None and previous.status == "archived":
            self.ctx.counters.already_archived += 1
            return
        try:
            timestamp = await self.wayback.newest_snapshot(job.url)
        except (httpx.HTTPError, CdxUnreadable) as exc:
            self._cdx_failed(job, exc)
            return
        if timestamp is not None:
            self._record(job, "archived", timestamp)
            self.ctx.counters.already_archived += 1
            return
        await self._capture(job)

    async def _capture(self, job: ArchiveJob) -> None:
        if self.capped:  # the cap was hit while this job was being looked up
            self.ctx.counters.archive_deferred += 1
            return
        self._apply(job, await self.capturer.capture(job.url, force_get=job.kind is Kind.AUDIO))

    def _cdx_failed(self, job: ArchiveJob, exc: Exception) -> None:
        # E24: submitting blind could create the duplicate capture this check prevents.
        message = f"the CDX lookup failed ({type(exc).__name__}: {exc}); not submitted"
        self._error(job, "cdx_failed", message)

    def _apply(self, job: ArchiveJob, result: CaptureResult) -> None:
        detail = result.detail
        match result.outcome:
            case CaptureOutcome.ARCHIVED:
                self._record(job, "archived", result.timestamp)
                self._saved(job, confirmed=True)
            case CaptureOutcome.SUBMITTED:
                self._record(job, "submitted", None)
                self._saved(job, confirmed=False)
            case CaptureOutcome.PENDING:  # E26
                self._record(job, "submitted", None)
                self._saved(job, confirmed=False)
                self._warning(job, "capture_pending", f"{detail}; the next run re-checks it")
            case CaptureOutcome.STATUS_UNKNOWN:
                self._record(job, "submitted", None)
                self._saved(job, confirmed=False)
                self._error(
                    job,
                    "capture_status_unknown",
                    f"submitted, but its status could not be read ({detail}); "
                    "the next run re-checks it",
                )
            case CaptureOutcome.FAILED:  # E25
                self._record(job, "failed", None)
                self._error(job, "capture_failed", detail)
            case CaptureOutcome.TARGET_RATE_LIMITED:  # E34
                self._record(job, "failed", None)
                self._error(job, "target_rate_limited", detail)
            case CaptureOutcome.URL_DAILY_CAP:  # E35
                self._record(job, "failed", None)
                self._warning(
                    job,
                    "url_capture_cap",
                    f"{detail}; the next run's CDX check finds today's captures",
                )
            case CaptureOutcome.DAILY_CAP:  # E27
                self._daily_cap(job, detail)

    def _saved(self, job: ArchiveJob, *, confirmed: bool) -> None:
        if confirmed:
            self.ctx.counters.archived += 1
        else:
            self.ctx.counters.archive_submitted += 1

    def _daily_cap(self, job: ArchiveJob, detail: str) -> None:
        """Stop archiving for this run; log the cap once (E27, decision 8)."""
        self.ctx.counters.archive_deferred += 1
        if self.capped:
            return
        self.capped = True
        self.ctx.archive_capped = True
        self.gate.close()
        self._error(
            job, "daily_cap", f"{detail}; archiving stops for this run and resumes on the next"
        )

    def _record(self, job: ArchiveJob, status: ArchiveStatus, timestamp: str | None) -> None:
        self.ledger.record_archive(
            job.url,
            status=status,
            snapshot_timestamp=timestamp,
            checked_at=self.ctx.deps.clock.now(),
        )

    def _error(self, job: ArchiveJob, kind: str, message: str) -> None:
        self.ctx.log.error(STAGE, kind, message, sermon_id=job.sermon_id, url=job.url)

    def _warning(self, job: ArchiveJob, kind: str, message: str) -> None:
        self.ctx.log.warning(STAGE, kind, message, sermon_id=job.sermon_id, url=job.url)
```

- [x] **Step 6: Run archiving alongside download or index**

In `src/sermon_crawler/app/run.py`:

1. Add `from sermon_crawler.app.archiving import archive_step` to the imports.
2. In `_run_steps`, replace everything from `resolutions = await resolve_all(ctx, matched)` to the end of the function with:

   ```python
       resolutions = await resolve_all(ctx, matched)
       # Archiving runs on its own queue (spec step 6): alongside the download step, or after
       # the synchronous index step, which holds the event loop until the CSV is written.
       # A TaskGroup cancels the other step if one is cancelled (Ctrl+C) or crashes.
       async with asyncio.TaskGroup() as steps:
           if ctx.options.archive:
               steps.create_task(archive_step(ctx, matched, resolutions))
           if ctx.options.index:
               index_step(ctx, matched, resolutions)
           elif not ctx.options.archive_only:
               steps.create_task(download_step(ctx, matched, resolutions))
       return None
   ```

3. Replace `_print_summary` with:

```python
def _print_summary(ctx: RunContext) -> None:
    lines = render_summary(
        ctx.counters,
        ctx.log,
        ctx.index_written,
        capture_slots=ctx.capture_slots,
        archive_capped=ctx.archive_capped,
    )
    for line in lines:
        ctx.say(line)
```

- [x] **Step 7: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/app tests/fitness -q`
Expected: PASS, including every M1 run-level test. They build `FetchOptions` without `archive`, so they do not archive.

If `test_archives_every_sermon_page_and_mp3_pages_first` fails on ordering, print `harness.wayback.submitted_urls()`. `_Archiver.run` drains one `Kind` completely before starting the next, so no mp3 job is popped until every page job has finished. A failure here means `run` is not draining kind by kind; fix that, don't loosen the assertion. (Queue order alone is not enough: jobs with different numbers of awaits before the gate reach it out of queue order. Task 7's series pages are the case that breaks it.)

- [x] **Step 8: Run the gate, then commit**

```bash
git add src/sermon_crawler/app tests/app tests/fitness/test_error_rows_have_tests.py
git commit -m "feat(app): archive sermon pages and mp3s alongside downloads"
```

---

> **As built (`8c4f6ee`):** diverged — `_saved()` drops its unused `job` parameter; `run.py` unwraps a single-exception `ExceptionGroup` from the TaskGroup, `archive_step` setup and slot read are guarded as E32, and `require_wayback` checks `Deps.wayback` before any step starts; reason: review finding (crashes surfaced as ExceptionGroup and an archive crash could cancel downloads). Later changed by `7701a03`: crash logging moves to a shared `ctx.log.unexpected()` helper and unreadable-page catches narrow from `httpx.HTTPError` to a shared `_UNREADABLE` tuple; by `13d4063`: the Ctrl+C message in `run.py` now depends on which steps were running, via a new `_interrupted_line()` helper, and `downloads.py`'s E32 logging also moves to `ctx.log.unexpected()`. By `6cd4f68`: the archive and download workers run under `asyncio.TaskGroup` instead of `asyncio.gather` (the `gather` code above is superseded), so a failing error handler cancels its siblings before the `Ledger` closes under them; new `app/crashes.py` (`crashes_of`, `sole_crash`) reads the groups, `run.py` gains `_record_crash` and the CLI prints each crash leaf by leaf, `RunContext` gains `downloads_started` and `archive_started`, and the cap guards that the TaskGroup made redundant are removed; reason: review finding (`gather` left siblings running against a closed ledger). Later changed by the round-2 fix: `_record_crash` logs per crash, work a failed worker left unstarted counts as deferred, and `downloads_started` clears when the download step finishes.

### Task 7: Series pages and freshness

**Files:**

- Modify: `src/sermon_crawler/app/archiving.py`, `src/sermon_crawler/app/summary.py`
- Modify tests: `tests/app/test_run_archive.py`, `tests/app/test_summary.py`, `tests/fitness/test_error_rows_have_tests.py`

**Interfaces:**

- Consumes: `SermonSource.series_listing` and `.parse_series_listing`, `compare_listings`, `Freshness` (Task 5); `FakeSource.listings`, `.listing_calls`; `FakeWayback.snapshots`, `.snapshot_html`, `.snapshot_errors`, `.live_pages` (Tasks 4, 5); the Task 6 archive step.
- Produces: `Kind.SERIES` (first `Kind` member, so `run` archives series pages first); `ArchiveJob.series: Series | None = None`; `plan_jobs` puts each distinct series page first.
- Produces: `Counters.series_fresh`, `Counters.series_resaved` (after `archive_deferred`).
- Log kinds this task adds (stage `archive`): errors `series_listing_empty` (E28), `snapshot_unavailable` (E29), `series_listing_failed` (decision 6); warning `snapshot_unparseable` (E30). A failed CDX lookup on a series page is `cdx_failed` (E24), as for any URL.

The series flow (spec §5 step 6) runs every run, whatever the ledger says:

1. Read the live listing. If that fails: error, no save. If it is empty: E28, no save.
2. Look up the newest snapshot in CDX. If that fails: E24, no save. If there is none: save.
3. Fetch the snapshot raw. If that fails: E29, no save.
4. Compare: `FRESH` records `archived` with the snapshot's timestamp and counts `series fresh`; `UNPARSEABLE` logs E30 and saves; `CHANGED` saves.
5. A save goes through the same capture and outcome handling as any URL; a successful one counts `series resaved`.

- [x] **Step 1: Write the failing tests**

Append to `tests/app/test_run_archive.py`. Merge the imports: `Series` from `sermon_crawler.domain.sermon`, and `SERIES_ONE` from `tests.factories`.

```python
ROMANS = Series(
    id=503, name="Romans", slug="romans", url="https://grace.example.org/sermons/series/romans/"
)
PEACE = make_sermon(
    id=9000,
    slug="example-sermon-fifty",
    title="Example Sermon Fifty",
    series=ROMANS,
    date=dt.date(2024, 3, 10),
    position=1,
    series_size=1,
)
JOHN = SERIES_ONE.url


def listing_html(*sermons: Sermon) -> str:
    """A fake snapshot: one sermon URL per line (FakeSource.parse_series_listing)."""
    return "\n".join(sermon.page_url for sermon in sermons)


async def test_series_pages_go_first_and_are_checked_once_per_series(harness: Harness) -> None:
    source = FakeSource([LIGHT, OTHER, PEACE])
    outcome = await harness.run(source, archive_only=True)
    assert sorted(source.listing_calls) == sorted([JOHN, ROMANS.url])
    assert set(harness.wayback.submitted_urls()[:2]) == {JOHN, ROMANS.url}
    assert outcome.counts()["series resaved"] == 2  # neither had a snapshot
    assert outcome.code is ExitCode.OK


class SlowListingSource(FakeSource):
    """A live series page slower than a CDX lookup, as it is against a real church site."""

    async def series_listing(self, series: Series) -> frozenset[str]:
        for _ in range(5):
            await asyncio.sleep(0)  # hand the loop to the other workers
        return await super().series_listing(series)


async def test_a_slow_series_page_is_still_submitted_before_any_sermon_page(
    harness: Harness,
) -> None:
    """Queue order alone would let a page job, with fewer awaits, reach the gate first."""
    await harness.run(SlowListingSource([LIGHT, OTHER]), archive_only=True)
    assert harness.wayback.submitted_urls()[0] == JOHN


async def test_a_series_page_matching_its_snapshot_is_left_alone(harness: Harness) -> None:
    harness.wayback.snapshots[JOHN] = "20251001000000"
    harness.wayback.snapshot_html[JOHN] = listing_html(LIGHT, OTHER)
    outcome = await harness.run(FakeSource([LIGHT, OTHER]), archive_only=True)
    assert JOHN not in harness.wayback.submitted_urls()
    with Ledger(harness.state / "state.db") as ledger:
        saved = ledger.archive_record(JOHN)
    assert saved is not None
    assert (saved.status, saved.snapshot_timestamp) == ("archived", "20251001000000")
    assert outcome.counts()["series fresh"] == 1


async def test_a_series_page_that_changed_since_its_snapshot_is_saved_again(
    harness: Harness,
) -> None:
    harness.wayback.snapshots[JOHN] = "20250902000000"
    harness.wayback.snapshot_html[JOHN] = listing_html(OTHER)  # LIGHT was preached since
    outcome = await harness.run(FakeSource([LIGHT, OTHER]), archive_only=True)
    assert JOHN in harness.wayback.submitted_urls()
    assert status_of(harness, JOHN) == "archived"
    assert outcome.counts()["series resaved"] == 1


async def test_series_pages_are_rechecked_every_run(harness: Harness) -> None:
    harness.wayback.live_pages[JOHN] = listing_html(LIGHT, OTHER)
    source = FakeSource([LIGHT, OTHER])
    await harness.run(source, archive_only=True)  # no snapshot yet: saved
    submissions = len(harness.wayback.submissions)
    second = await harness.run(source, archive_only=True)
    assert source.listing_calls == [JOHN, JOHN]  # checked again despite the ledger
    assert len(harness.wayback.submissions) == submissions  # now fresh: nothing submitted
    assert second.counts()["series fresh"] == 1
    assert second.code is ExitCode.OK


async def test_a_live_series_page_that_cannot_be_read_is_not_saved(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    source.listings[JOHN] = httpx.ConnectError("site down")
    outcome = await harness.run(source, archive_only=True)
    assert JOHN not in harness.wayback.submitted_urls()
    assert len(entries_of_kind(harness, "series_listing_failed")) == 1
    assert outcome.code is ExitCode.ERRORS


async def test_a_cdx_failure_on_a_series_page_does_not_submit_it(harness: Harness) -> None:
    harness.wayback.cdx_errors[JOHN] = httpx.ReadTimeout("CDX timed out")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert JOHN not in harness.wayback.submitted_urls()
    assert [entry["url"] for entry in entries_of_kind(harness, "cdx_failed")] == [JOHN]
    assert outcome.code is ExitCode.ERRORS


async def test_e28_an_empty_live_series_listing_is_not_saved(harness: Harness) -> None:
    source = FakeSource([LIGHT])
    source.listings[JOHN] = frozenset()
    outcome = await harness.run(source, archive_only=True)
    assert JOHN not in harness.wayback.submitted_urls()
    [entry] = entries_of_kind(harness, "series_listing_empty")
    assert entry["url"] == JOHN
    assert outcome.code is ExitCode.ERRORS


async def test_e29_a_series_snapshot_that_cannot_be_fetched_is_not_saved(
    harness: Harness,
) -> None:
    harness.wayback.snapshots[JOHN] = "20250902000000"
    harness.wayback.snapshot_errors[JOHN] = httpx.ReadTimeout("snapshot timed out")
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert JOHN not in harness.wayback.submitted_urls()
    assert len(entries_of_kind(harness, "snapshot_unavailable")) == 1
    assert outcome.code is ExitCode.ERRORS


async def test_e30_an_unparseable_series_snapshot_is_saved_with_a_warning(
    harness: Harness,
) -> None:
    harness.wayback.snapshots[JOHN] = "20250902000000"
    harness.wayback.snapshot_html[JOHN] = ""  # lists no sermons
    outcome = await harness.run(FakeSource([LIGHT]), archive_only=True)
    assert JOHN in harness.wayback.submitted_urls()
    assert "snapshot_unparseable" in harness.kinds("warnings")
    assert outcome.code is ExitCode.OK
```

In `tests/app/test_summary.py`, change the expected first line (set in Task 6) to:

```python
    assert lines[0] == (
        "Summary: matched 3, downloaded 2, renamed 0, adopted 0, skipped 0, indexed 0, "
        "no audio 1, archived 0, already archived 0, archive submitted 0, archive deferred 0, "
        "series fresh 0, series resaved 0, warnings 1, errors 0"
    )
```

Every error row now has a test, so the fitness test's pending set goes away. Replace `tests/fitness/test_error_rows_have_tests.py` with:

```python
"""Spec section 8: every error-handling row E1-E35 has a test named test_e<N>_..."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "docs" / "superpowers" / "specs" / "2026-10-01-sermon-crawler-design.md"


def spec_rows() -> set[int]:
    text = SPEC.read_text(encoding="utf-8")
    return {int(n) for n in re.findall(r"^\| E(\d+) \|", text, flags=re.MULTILINE)}


def rows_with_tests() -> set[int]:
    found: set[int] = set()
    for path in (ROOT / "tests").rglob("test_*.py"):
        text = path.read_text(encoding="utf-8")
        found.update(int(n) for n in re.findall(r"def test_e(\d+)_", text))
    return found


def test_the_spec_table_was_found() -> None:
    assert spec_rows() == set(range(1, 36))


def test_every_error_row_has_a_test() -> None:
    assert sorted(spec_rows() - rows_with_tests()) == []
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/app tests/fitness -q`
Expected: FAIL. No series page is checked (`listing_calls` is empty), and the summary has no series counters. `test_a_slow_series_page_is_still_submitted_before_any_sermon_page` fails because no series page is submitted; it guards Task 6's kind-by-kind drain against a regression to a single shared queue. The fitness tests already pass, because the `test_e28_`–`test_e30_` names exist from Step 1; their run-level tests are among the failures.

- [x] **Step 3: Add the series counters**

In `src/sermon_crawler/app/summary.py`, add after `archive_deferred: int = 0`:

```python
    series_fresh: int = 0
    series_resaved: int = 0
```

- [x] **Step 4: Add series pages to the archive step**

In `src/sermon_crawler/app/archiving.py`:

1. Add `from sermon_crawler.archive.freshness import Freshness, compare_listings` and change the `domain.sermon` import to `from sermon_crawler.domain.sermon import Series, Sermon, SermonKey`.
2. Change the module docstring to `"""Step 6: save series pages, sermon pages, and mp3s to the Wayback Machine (spec section 5)."""`.
3. Replace `Kind` and `ArchiveJob` with:

   ```python
   class Kind(Enum):
       """What an archived URL is. Archived kind by kind in this order (spec section 5, step 6)."""

       SERIES = "series"
       PAGE = "page"
       AUDIO = "audio"


   @dataclass(frozen=True)
   class ArchiveJob:
       """One URL to archive; ``sermon_id`` labels its log entries, ``series`` its listing."""

       kind: Kind
       url: str
       sermon_id: int | None
       series: Series | None = None
   ```

4. In `plan_jobs`, change the docstring's first line to `"""Every URL the run archives, each once: series pages, sermon pages, then mp3s.` and insert this loop before the sermon-page loop:

   ```python
       for sermon in sermons:
           add(ArchiveJob(Kind.SERIES, sermon.series.url, None, sermon.series))
   ```

5. In `_Archiver._archive`, insert at the top of the method body:

   ```python
           if job.kind is Kind.SERIES:
               await self._series(job)  # re-checked every run, whatever the ledger says
               return
   ```

6. Add this method to `_Archiver`, after `_capture`:

   ```python
       async def _series(self, job: ArchiveJob) -> None:
           """Save a series page only when its newest snapshot is missing or out of date."""
           if job.series is None:
               msg = f"series job without a series: {job.url}"
               raise ValueError(msg)
           source = self.ctx.deps.source
           try:
               live = await source.series_listing(job.series)
           except httpx.HTTPError as exc:
               message = f"the live series page could not be read ({type(exc).__name__}: {exc})"
               self._error(job, "series_listing_failed", f"{message}; not saved")
               return
           if not live:  # E28
               self._error(
                   job,
                   "series_listing_empty",
                   "the live series page lists no sermons, so its markup has probably changed; "
                   "not saved",
               )
               return
           try:
               timestamp = await self.wayback.newest_snapshot(job.url)
           except (httpx.HTTPError, CdxUnreadable) as exc:
               self._cdx_failed(job, exc)
               return
           if timestamp is not None:
               try:
                   snapshot = await self.wayback.fetch_snapshot(job.url, timestamp)
               except httpx.HTTPError as exc:  # E29
                   message = f"snapshot {timestamp} could not be fetched ({type(exc).__name__})"
                   self._error(job, "snapshot_unavailable", f"{message}; not saved")
                   return
               freshness = compare_listings(live, source.parse_series_listing(snapshot))
               if freshness is Freshness.FRESH:
                   self._record(job, "archived", timestamp)
                   self.ctx.counters.series_fresh += 1
                   return
               if freshness is Freshness.UNPARSEABLE:  # E30
                   self._warning(
                       job,
                       "snapshot_unparseable",
                       f"snapshot {timestamp} lists no sermons; saving the page again",
                   )
           await self._capture(job)
   ```

7. Replace `_saved` with:

```python
    def _saved(self, job: ArchiveJob, *, confirmed: bool) -> None:
        if job.kind is Kind.SERIES:
            self.ctx.counters.series_resaved += 1
        elif confirmed:
            self.ctx.counters.archived += 1
        else:
            self.ctx.counters.archive_submitted += 1
```

- [x] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/app tests/fitness -q`
Expected: PASS, including every Task 6 test. Their assertions filter on page and mp3 URLs, so the extra series page does not disturb them.

- [x] **Step 6: Run the gate, then commit**

```bash
git add src/sermon_crawler/app tests/app tests/fitness/test_error_rows_have_tests.py
git commit -m "feat(app): re-save series pages only when their snapshot is stale"
```

---

> **As built (`b6a0de6`):** diverged — the fitness test is `ast`-based, not the regex `rows_with_tests()` prescribed above; reason: review finding (a comment, docstring, nested def or skipped test satisfied an E-row; `afadf96`, hardened in the round-2 fix to cover `from pytest import mark`, class, annotated and augmented `pytestmark`, `live`, an empty `parametrize` and an opening `pytest.skip`). Later changed by `7701a03`: the live series page read's exception catch narrows from `httpx.HTTPError` to the shared `_UNREADABLE` tuple, and its crash logging also moves to `ctx.log.unexpected()`.

### Task 8: CLI flags, keys, the Wayback client, and docs

**Files:**

- Modify: `src/sermon_crawler/cli.py`, `src/sermon_crawler/app/context.py`
- Modify: `README.md`, `docs/manual-checklist.md`, `tests/test_live.py`
- Test: `tests/test_cli.py`

**Interfaces:**

- Consumes: `load_keys`, `KeysIncomplete`, `IaKeys` (Task 2); `Wayback` (Task 3); `WAYBACK_TIMEOUT_SECONDS` (Task 2); `FetchOptions.archive`/`.archive_only`, `Deps.wayback` (Task 6).
- Produces: `FetchOptions.ia_keys: IaKeys | None = None` (its `repr` hides the secret).
- Produces: the `--no-archive` and `--archive-only` flags on `sermons fetch`. E1 (exit 2, before any network call) now also covers `--index --archive-only`, `--archive-only --no-archive`, and exactly one IA key.
- `_fetch(options)` builds a `Wayback` on a second `httpx.AsyncClient` (timeout `WAYBACK_TIMEOUT_SECONDS`) when `options.archive` is set, and passes it as `Deps.wayback`.

- [x] **Step 1: Write the failing tests**

In `tests/test_cli.py`:

1. Merge these imports into the existing block: `from sermon_crawler.archive.credentials import IaKeys`, `from sermon_crawler.archive.wayback import Wayback`.
2. Add, after `pytestmark`:

   ```python
   SECRET = "s3cr3t-value"


   @pytest.fixture(autouse=True)
   def no_ia_keys(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
       """Keys in the developer's environment or ./.env must not reach these tests."""
       monkeypatch.delenv("IA_ACCESS_KEY", raising=False)
       monkeypatch.delenv("IA_SECRET_KEY", raising=False)
       monkeypatch.chdir(tmp_path)
   ```

3. Append:

```python
def test_archiving_is_on_by_default(captured: list[FetchOptions]) -> None:
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 0
    [options] = captured
    assert (options.archive, options.archive_only, options.ia_keys) == (True, False, None)


def test_no_archive_turns_archiving_off(captured: list[FetchOptions]) -> None:
    assert cli.main(["fetch", "--church", "grace-fellowship", "--no-archive"]) == 0
    [options] = captured
    assert options.archive is False


@pytest.mark.parametrize(
    ("flags", "archive"), [(["--index"], True), (["--index", "--no-archive"], False)]
)
def test_index_and_archiving_are_independent(
    flags: list[str], archive: bool, captured: list[FetchOptions]
) -> None:
    assert cli.main(["fetch", "--church", "grace-fellowship", *flags]) == 0
    [options] = captured
    assert (options.index, options.archive, options.archive_only) == (True, archive, False)


def test_archive_only_archives_and_does_nothing_else(captured: list[FetchOptions]) -> None:
    assert cli.main(["fetch", "--church", "grace-fellowship", "--archive-only"]) == 0
    [options] = captured
    assert (options.archive, options.archive_only, options.index) == (True, True, False)


def test_keys_come_from_the_environment(
    captured: list[FetchOptions], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IA_ACCESS_KEY", "acc355")
    monkeypatch.setenv("IA_SECRET_KEY", SECRET)
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 0
    assert captured[0].ia_keys == IaKeys("acc355", SECRET)


def test_keys_come_from_a_dotenv_file_in_the_working_directory(
    captured: list[FetchOptions], tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text(
        f"IA_ACCESS_KEY=acc355\nIA_SECRET_KEY={SECRET}\n", encoding="utf-8"
    )
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 0
    assert captured[0].ia_keys == IaKeys("acc355", SECRET)


@pytest.mark.parametrize(
    "flags", [["--index", "--archive-only"], ["--archive-only", "--no-archive"]]
)
def test_e1_conflicting_archive_flags_exit_2(
    flags: list[str], captured: list[FetchOptions]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["fetch", "--church", "grace-fellowship", *flags])
    assert exit_info.value.code == 2
    assert captured == []


def test_e1_exactly_one_ia_key_exits_2_before_any_network_call(
    captured: list[FetchOptions],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("IA_ACCESS_KEY", "acc355")
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["fetch", "--church", "grace-fellowship"])
    assert exit_info.value.code == 2
    assert captured == []
    assert "IA_SECRET_KEY is not" in capsys.readouterr().err


async def test_fetch_builds_a_wayback_only_when_archiving(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[Deps] = []

    def fake_make_source(church: Church, client: httpx.AsyncClient, clock: Clock) -> SermonSource:
        return FakeSource([])

    async def fake_run_fetch(options: FetchOptions, deps: Deps, out: object) -> ExitCode:
        ran.append(deps)
        return ExitCode.OK

    monkeypatch.setattr(cli, "make_source", fake_make_source)
    monkeypatch.setattr(cli, "run_fetch", fake_run_fetch)
    await cli._fetch(FetchOptions(church=CHURCH))
    keys = IaKeys("acc355", SECRET)
    await cli._fetch(FetchOptions(church=CHURCH, archive=True, ia_keys=keys))
    await cli._fetch(FetchOptions(church=CHURCH, archive=True))
    without, with_keys, anonymous = ran
    assert without.wayback is None
    assert isinstance(with_keys.wayback, Wayback)
    assert with_keys.wayback.authenticated is True
    assert isinstance(anonymous.wayback, Wayback)
    assert anonymous.wayback.authenticated is False


def test_options_never_show_the_ia_secret() -> None:
    options = FetchOptions(church=CHURCH, ia_keys=IaKeys("acc355", SECRET))
    assert SECRET not in repr(options)
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/test_cli.py -q`
Expected: FAIL. argparse rejects `--no-archive` and `--archive-only` (exit 2 in tests that expect 0), and `FetchOptions` has no `ia_keys`.

- [x] **Step 3: Carry the keys in the options**

In `src/sermon_crawler/app/context.py`, add `from sermon_crawler.archive.credentials import IaKeys` to the imports, and add `ia_keys: IaKeys | None = None` as the last field of `FetchOptions` (after `archive_only`).

- [x] **Step 4: Add the flags, the key check, and the Wayback client**

In `src/sermon_crawler/cli.py`:

1. Add imports (merge with the existing block): `import contextlib`, `import os`, `from sermon_crawler.archive.credentials import KeysIncomplete, load_keys`, `from sermon_crawler.archive.wayback import Wayback`. Change the config import to `from sermon_crawler.config import HTTP_TIMEOUT_SECONDS, USER_AGENT, WAYBACK_TIMEOUT_SECONDS`.
2. In `build_parser`, after the `--index` argument:

   ```python
       fetch.add_argument(
           "--no-archive", action="store_true", help="save nothing to the Wayback Machine"
       )
       fetch.add_argument(
           "--archive-only",
           action="store_true",
           help="only save to the Wayback Machine; no download or index",
       )
   ```

3. In `parse_fetch_options`, insert before `return FetchOptions(`:

   ```python
       if args.archive_only and args.index:
           parser.error("--archive-only cannot be combined with --index")
       if args.archive_only and args.no_archive:
           parser.error("--archive-only with --no-archive leaves nothing to do")
       try:
           keys = load_keys(os.environ, Path(".env"))
       except KeysIncomplete as exc:
           parser.error(str(exc))
   ```

   and add these arguments to the `FetchOptions(...)` call, after `index=args.index`:

   ```python
           archive=not args.no_archive,
           archive_only=args.archive_only,
           ia_keys=keys,
   ```

4. Replace `_fetch` with:

```python
async def _fetch(options: FetchOptions) -> ExitCode:
    """Build real dependencies and run one fetch; tests replace this seam.

    Exactly one source is built per run and shared through ``Deps`` by catalog building
    and audio-URL resolution, so the per-source request cap holds for the whole run. The
    Wayback Machine gets a client of its own: CDX lookups need a longer timeout, and the
    Internet Archive keys travel only in that client's requests, never to a church's site.
    """
    clock = SystemClock()
    async with contextlib.AsyncExitStack() as stack:
        client = await stack.enter_async_context(_client(HTTP_TIMEOUT_SECONDS))
        wayback: Wayback | None = None
        if options.archive:
            archive_client = await stack.enter_async_context(_client(WAYBACK_TIMEOUT_SECONDS))
            wayback = Wayback(archive_client, clock, options.ia_keys)
        deps = Deps(
            source=make_source(options.church, client, clock),
            client=client,
            clock=clock,
            wayback=wayback,
        )
        return await run_fetch(options, deps, sys.stdout)


def _client(timeout: float) -> httpx.AsyncClient:
    """An HTTP client with the ordinary browser User-Agent every request uses."""
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True
    )
```

- [x] **Step 5: Keep the live test away from the Wayback Machine**

Spec §8 says the live smoke test never touches the Wayback Machine, and archiving is now on by default. The M1 live test runs the real CLI to download one sermon. In `tests/test_live.py`, add `"--no-archive",` to the argv list in `_run_one_sermon`, after `"--out", str(tmp_path),`. Then search `tests/test_live.py` for `"fetch"` (with the Grep tool). There must be exactly one match, the argv in `_run_one_sermon`; any other `fetch` argv needs `--no-archive` too.

`fetch` now validates IA keys even with `--no-archive` (decision 10), so a developer shell or `./.env` holding exactly one key would fail the live tests with an unrelated exit 2. The live tests do not change directory, so `./.env` is the repo's own file. Add this fixture after `pytestmark` in `tests/test_live.py`, and add `"no_ia_keys"` to the `pytest.mark.usefixtures(...)` call in `pytestmark`:

```python
@pytest.fixture
def no_ia_keys(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The live run never archives, so stray IA keys must not fail it (decision 10)."""
    monkeypatch.delenv("IA_ACCESS_KEY", raising=False)
    monkeypatch.delenv("IA_SECRET_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # away from any ./.env in the repo
```

- [x] **Step 6: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/test_cli.py tests/app -q`
Expected: PASS.

- [x] **Step 7: Update the README**

Replace `README.md` with:

````markdown
# sermon-crawler

Downloads a church's sermon recordings as consistently named, ID3-tagged mp3 files, or
writes a CSV table of contents of them, and saves the sermon pages, mp3s, and series pages
to the Internet Archive's Wayback Machine. The design is in
[the spec](docs/superpowers/specs/2026-10-01-sermon-crawler-design.md).

## Setup

```bash
uv sync
```

To archive with Internet Archive keys (strongly recommended; see [Archiving](#archiving)),
copy `.env.example` to `.env` and fill in both keys.

## Use

```bash
uv run sermons churches
uv run sermons fetch --church grace-fellowship --from 2024-01-01 --to 2024-06-30
uv run sermons fetch --church grace-fellowship --speaker bob --series genesis
uv run sermons fetch --church grace-fellowship --book luke --dry-run
uv run sermons fetch --church grace-fellowship --index
uv run sermons fetch --church grace-fellowship --no-archive
uv run sermons fetch --church grace-fellowship --archive-only
```

- **Filters:** different flags combine with AND; a repeated flag combines with OR.
  `--speaker` and `--series` match name substrings, and `--book` accepts aliases (`1 Cor`,
  `Jn`).
- **`--dry-run`** prints the target filenames without fetching or archiving anything else.
- **`--index`** writes `index.csv` instead of downloading. The index accumulates across runs.
  Cell values come straight from the church's website and are written unmodified, so a title
  beginning with `=`, `+`, `-` or `@` would be treated as a formula if the file is opened in
  Excel; the index is meant for your own use, so no escaping is applied.
- **`--refresh`** rebuilds the cached catalog, which is otherwise reused for 12 hours.

Files are named `{date} - {series} {position} - {speaker} - {passages} - {title}.mp3`, and
empty fields are omitted.

## Archiving

Unless `--no-archive` is given, every run, `--index` runs included, also asks the Wayback
Machine to save each matched sermon's page, each mp3 it found, and each series page those
sermons belong to.

- A sermon page or mp3 the Wayback Machine already holds is not saved again. A series page
  is saved again only when the live page lists different sermons from its newest snapshot.
- **`--no-archive`** downloads (or indexes) without archiving.
- **`--archive-only`** archives without downloading or indexing. It cannot be combined with
  `--index` or `--no-archive`.
- **Keys:** set `IA_ACCESS_KEY` and `IA_SECRET_KEY` (from
  <https://archive.org/account/s3.php>) in the environment, or in a `.env` file in the
  folder you run `sermons` from. Set both or neither. Without keys, archiving is anonymous
  and slow: about 2 captures a minute and 200 a day.
- **Daily limits:** with keys, Save Page Now captures about 5 GB a day, so archiving every
  mp3 of a large catalog takes several daily runs. When a daily cap is reached, the run
  stops archiving, finishes everything else, and reports how many URLs it deferred; the next
  run picks them up. Pages are saved before mp3s, so a cap never holds back the small pages.

## Notes

- All requests use an ordinary browser User-Agent, because some hosts block identifying
  crawler agents.

## Library layout

```text
sermons/
  Grace Fellowship/            mp3s and index.csv
  .state/
    catalog/               cached catalog per church
    state.db               what has been downloaded and archived
    runs/<stamp>/          errors.jsonl and warnings.jsonl for each run
```

## Exit codes

| Code | Meaning |
|---|---|
| 0 | No errors (warnings never count) |
| 1 | Errors were logged; see the run's `errors.jsonl` |
| 2 | Bad arguments, conflicting flags, only one Internet Archive key set, or a `--speaker`/`--series` that matches nothing |
| 3 | The library is locked by another run, or no catalog could be loaded |
| 130 | Interrupted with Ctrl+C |

## Development

```bash
uv run ruff format . && uv run ruff check --fix . && uv run lint-imports && uv run mypy && uv run pytest --no-testmon -n auto -q -m "not live"
uv run pytest --no-testmon -m live
```

The second command is opt-in. It checks that the extractors still match the real site; it
never archives. For a fast loop while editing, run bare `uv run pytest`: testmon runs only
the tests affected by your changes.
````

- [x] **Step 8: Update the manual checklist**

In `docs/manual-checklist.md`, change the opening sentence's list to read `tagging, naming, indexing, archiving, or shutdown` (keep `tagging`: the first two items check tags), and replace the item `- [ ] After M2: open one Wayback snapshot each of a sermon page, an mp3, and a series page.` with:

```markdown
- [x] After an archiving run, open one Wayback snapshot each of a sermon page, an mp3, and
      a series page (`https://web.archive.org/web/*/<url>`). Check that each opens and
      shows the page or plays the audio.
- [x] Without keys (`IA_ACCESS_KEY` and `IA_SECRET_KEY` unset, no `.env`), run
      `--archive-only` for one sermon (`--from` and `--to` on its date). Check that the run
      exits 0 and records the page as `submitted`, and that a run a day later finds the
      snapshot and records it `archived`. The SPN2 doc does not describe anonymous
      submissions, so this is the only check that they work.
- [x] Run once with keys and press Ctrl+C while archiving. Check that no `.part` file
      remains, the next run starts without a lock error, and it re-checks the URL that was
      in flight.
```

- [x] **Step 9: Run the gate, then commit**

The gate runs markdownlint through pre-commit on commit, so fix any README or checklist finding it reports.

```bash
git add src/sermon_crawler/cli.py src/sermon_crawler/app/context.py tests/test_cli.py tests/test_live.py README.md docs/manual-checklist.md
git commit -m "feat(cli): archive by default, add --no-archive, --archive-only and IA keys"
```

---

> **As built (`d9f3858`):** matches plan. The three new `docs/manual-checklist.md` items were left unchecked (`- [ ]`) on purpose: no live Wayback run has been performed yet.

### Task 9: The mutation-gate driver

**Files:**

- Create: `scripts/mutation_gate.py`, `docs/mutation/` (written by the first real run)
- Modify: `pyproject.toml` (mypy `files`), `.gitignore`, `README.md` (Development)
- Test: `tests/scripts/__init__.py` (empty), `tests/scripts/test_mutation_gate.py`

**Interfaces:**

- Consumes: `README.md` as Task 8 leaves it. Task 8 replaces the whole file and this task appends to its Development section, so run this task after Task 8.
- Produces: `uv run python scripts/mutation_gate.py [target ...]`. It runs every target in `TARGETS` order (or only the named ones, in the order given), then exits 0 only if every target produced mutants and each was zapped or pardoned. Exit 1 if any target failed, exit 2 for an unknown target name, exit 3 when the gate could not reach a verdict (a red baseline, a missing or malformed report; added by `96ec6f8`).
- Produces (module functions, tested): `parse_collected(stdout, returncode, stderr='') -> list[str]`, `chunk_node_ids(node_ids, budget) -> list[list[str]]`, `read_chunk_report(path, returncode) -> dict`, `merge_reports(reports) -> dict`, `gate_verdict(summary) -> int`, `write_evidence(target, merged, evidence_dir) -> Path`, `render_survivors_table(records) -> str`, `write_survivors_table(evidence_dir) -> Path`, `run_target(target, subset) -> int`, `main(argv) -> int`; constants `TARGETS`, `PYTEST_PREFIX`, `CHAR_BUDGET`, `EVIDENCE_DIR`; `GateFailure`.
- Outputs: `docs/mutation/<module>.json` per target (counts plus every mutant not zapped; deterministic, committed) and `docs/mutation/survivors.md` (the known-survivors table, spec §8 (d), regenerated from every evidence file on each run).

This is a port of a sibling project's `scripts/mutation_gate_run.py` and `mutation_gate.sh` (read both before starting). The bash wrapper's target loop moves into Python, so one file does all four jobs the spec lists: (a) chunk node IDs and merge per-chunk results; (b) one module per target with a pinned test subset, highest-value module first; (c) run every target and collect failures; (d) record survivors in a table. The sibling project's driver's hard-won failure modes all fail loudly here too: no tests collected, a parse that disagrees with pytest's count, a chunk that wrote no report, an unknown status, and zero mutants.

`domain/church.py` and `domain/sermon.py` are not targets. `church.py` is a bare dataclass: it yields no mutants, and a target that yields no mutants fails the gate. `sermon.py` does yield a few mutants, in `SermonDraft.placed()` and `Sermon.key`, but both only copy fields that are already validated. The naming and positions tests exercise them, so a fifth pinned target would add run time without guarding any real logic.

- [x] **Step 1: Write the failing tests**

Create empty `tests/scripts/__init__.py`, then `tests/scripts/test_mutation_gate.py`:

```python
"""The mutation gate's driver decides whether the gate passed, so its failure paths are held
down here: a gate that cannot fail is not a gate (a sibling project learned this the hard way).
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DRIVER_PATH = REPO_ROOT / "scripts" / "mutation_gate.py"


def _driver() -> ModuleType:
    """Load the script by path: ``scripts/`` is not a package and should not become one."""
    spec = importlib.util.spec_from_file_location("mutation_gate", DRIVER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


driver = _driver()

COLLECT_OUTPUT = """tests/domain/test_naming.py::test_a
tests/domain/test_naming.py::test_b

2 tests collected in 0.11s
"""


def _result(gremlin_id: str, status: str, description: str = "== to !=") -> dict[str, Any]:
    return {
        "gremlin_id": gremlin_id,
        "file_path": "C:/somewhere/naming.py",
        "line_number": 12,
        "status": status,
        "operator": "comparison",
        "description": description,
        "selected_tests": ["tests/domain/test_naming.py::test_a"],
    }


def test_targets_are_domain_modules_with_existing_pinned_tests() -> None:
    assert [target for target, _ in driver.TARGETS][:2] == [
        "src/sermon_crawler/domain/naming.py",
        "src/sermon_crawler/domain/bible.py",
    ]  # highest value first (spec section 8)
    for target, subset in driver.TARGETS:
        assert target.startswith("src/sermon_crawler/domain/")
        assert (REPO_ROOT / target).is_file()
        assert subset
        assert all((REPO_ROOT / path).is_file() for path in subset)


def test_chunks_stay_under_the_character_budget() -> None:
    node_ids = [f"tests/domain/test_x.py::test_{n}" for n in range(200)]
    chunks = driver.chunk_node_ids(node_ids, 500)
    assert chunks
    assert all(len(" ".join(chunk)) <= 500 for chunk in chunks)


def test_chunking_loses_no_node_id_and_keeps_the_order() -> None:
    node_ids = [f"tests/domain/test_x.py::test_{n}" for n in range(200)]
    chunks = driver.chunk_node_ids(node_ids, 500)
    assert [node_id for chunk in chunks for node_id in chunk] == node_ids


def test_a_node_id_longer_than_the_budget_still_gets_a_chunk() -> None:
    """It cannot be split, and dropping it would silently shrink the test subset."""
    long_id = "tests/domain/test_x.py::test_" + "a" * 100
    assert driver.chunk_node_ids([long_id], 10) == [[long_id]]


def test_no_tests_means_no_chunks() -> None:
    assert driver.chunk_node_ids([], 500) == []


def test_node_ids_come_from_the_collect_output() -> None:
    assert driver.parse_collected(COLLECT_OUTPUT, 0) == [
        "tests/domain/test_naming.py::test_a",
        "tests/domain/test_naming.py::test_b",
    ]


def test_a_subset_that_collected_nothing_is_refused() -> None:
    """A renamed pinned test file would otherwise report zero survivors and pass."""
    with pytest.raises(driver.GateFailure, match="collected no tests"):
        driver.parse_collected("\nno tests ran in 0.01s\n", 0)


def test_a_failed_collect_run_is_refused() -> None:
    with pytest.raises(driver.GateFailure, match="exited 4"):
        driver.parse_collected(COLLECT_OUTPUT, 4)


def test_a_parse_that_disagrees_with_pytests_own_count_is_refused() -> None:
    with pytest.raises(driver.GateFailure, match="output format has changed"):
        driver.parse_collected(COLLECT_OUTPUT.replace("2 tests", "3 tests"), 0)


def test_a_collect_output_with_no_collected_line_is_refused() -> None:
    """A changed or localized summary line must not let the node-ID parse go unchecked."""
    stdout = "tests/domain/test_naming.py::test_a\ntests/domain/test_naming.py::test_b\n"
    with pytest.raises(driver.GateFailure, match="no 'N tests collected' line"):
        driver.parse_collected(stdout, 0)


def test_a_chunk_that_wrote_no_report_is_refused(tmp_path: Path) -> None:
    """A dead pytest subprocess must not look like a chunk with nothing to report."""
    with pytest.raises(driver.GateFailure, match="did not run"):
        driver.read_chunk_report(tmp_path / "gremlins.json", 1)


def test_a_written_report_is_read_back(tmp_path: Path) -> None:
    path = tmp_path / "gremlins.json"
    path.write_text(json.dumps({"results": [_result("g001", "zapped")]}), encoding="utf-8")
    assert driver.read_chunk_report(path, 0)["results"][0]["gremlin_id"] == "g001"


def test_a_mutant_zapped_in_any_chunk_is_zapped() -> None:
    merged = driver.merge_reports(
        [{"results": [_result("g001", "survived")]}, {"results": [_result("g001", "zapped")]}]
    )
    assert (merged["summary"]["zapped"], merged["summary"]["unresolved"]) == (1, 0)


def test_an_error_in_one_chunk_cannot_hide_a_survivor_in_another() -> None:
    merged = driver.merge_reports(
        [{"results": [_result("g001", "error")]}, {"results": [_result("g001", "survived")]}]
    )
    assert (merged["summary"]["survived"], merged["summary"]["unresolved"]) == (1, 1)


def test_every_mutant_lands_in_exactly_one_status_bucket() -> None:
    buckets = ["zapped", "survived", "error", "timeout", "pardoned"]
    reports = [{"results": [_result(f"g{n:03d}", status)]} for n, status in enumerate(buckets)]
    summary = driver.merge_reports(reports)["summary"]
    assert summary["total"] == 5
    assert sum(summary[bucket] for bucket in buckets) == 5
    assert summary["unresolved"] == 3  # survived, error, timeout


def test_an_unrecognised_status_is_refused() -> None:
    with pytest.raises(driver.GateFailure, match="unknown gremlin status"):
        driver.merge_reports([{"results": [_result("g001", "skipped")]}])


@pytest.mark.parametrize(
    ("total", "unresolved", "verdict"), [(8, 0, 0), (8, 1, 1), (0, 0, 1)]
)
def test_the_verdict_passes_only_a_clean_target_that_had_mutants(
    total: int, unresolved: int, verdict: int
) -> None:
    assert driver.gate_verdict({"total": total, "unresolved": unresolved}) == verdict


def test_evidence_keeps_only_deterministic_fields(tmp_path: Path) -> None:
    merged = driver.merge_reports(
        [{"results": [_result("g002", "survived"), _result("g001", "zapped")]}]
    )
    path = driver.write_evidence("src/sermon_crawler/domain/naming.py", merged, tmp_path)
    record = json.loads(path.read_text(encoding="utf-8"))
    assert path.name == "naming.json"
    assert record["summary"]["total"] == 2
    assert record["not_zapped"] == [
        {
            "gremlin_id": "g002",
            "status": "survived",
            "line_number": 12,
            "operator": "comparison",
            "description": "== to !=",
        }
    ]


def test_the_survivors_table_lists_every_mutant_not_zapped() -> None:
    record = {
        "target": "src/sermon_crawler/domain/naming.py",
        "summary": {},
        "not_zapped": [
            {
                "gremlin_id": "g002",
                "status": "survived",
                "line_number": 12,
                "operator": "comparison",
                "description": "a | b",
            }
        ],
    }
    table = driver.render_survivors_table([record])
    assert "| naming.py | 12 | comparison | a \\| b | survived |" in table
    assert table.startswith("# Known surviving mutants\n")
    assert table.endswith("\n")


def test_the_survivors_table_says_so_when_nothing_survived() -> None:
    record = {"target": "src/sermon_crawler/domain/bible.py", "summary": {}, "not_zapped": []}
    table = driver.render_survivors_table([record])
    assert "No surviving mutants." in table
    assert "`bible.py`" in table


def test_the_survivors_table_is_rebuilt_from_every_evidence_file(tmp_path: Path) -> None:
    for name, status in [("naming", "survived"), ("bible", "zapped")]:
        merged = driver.merge_reports([{"results": [_result("g001", status)]}])
        driver.write_evidence(f"src/sermon_crawler/domain/{name}.py", merged, tmp_path)
    path = driver.write_survivors_table(tmp_path)
    table = path.read_text(encoding="utf-8")
    assert path == tmp_path / "survivors.md"
    assert "| naming.py | 12 | comparison | == to != | survived |" in table
    assert "Targets recorded: `bible.py`, `naming.py`." in table


def test_a_target_merges_its_chunks_into_one_evidence_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    node_ids = ["tests/domain/test_naming.py::test_a", "tests/domain/test_naming.py::test_b"]
    reports: list[dict[str, Any]] = [
        {"results": [_result("g001", "survived")]},
        {"results": [_result("g001", "zapped")]},
    ]
    chunk_reports = iter(reports)
    chunks: list[list[str]] = []

    def fake_run_chunk(target: str, chunk: list[str], report_dir: Path) -> dict[str, Any]:
        chunks.append(list(chunk))
        return next(chunk_reports)

    monkeypatch.setattr(driver, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(driver, "COVERAGE_DIR", tmp_path / "coverage")
    monkeypatch.setattr(driver, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(driver, "CHAR_BUDGET", 40)  # one node ID per chunk
    monkeypatch.setattr(driver, "collect_node_ids", lambda subset: node_ids)
    monkeypatch.setattr(driver, "run_chunk", fake_run_chunk)
    target = "src/sermon_crawler/domain/naming.py"
    assert driver.run_target(target, ("tests/domain/test_naming.py",)) == 0
    assert chunks == [[node_ids[0]], [node_ids[1]]]
    record = json.loads((tmp_path / "evidence" / "naming.json").read_text(encoding="utf-8"))
    assert (record["summary"]["zapped"], record["summary"]["unresolved"]) == (1, 0)


def test_a_target_that_cannot_be_judged_fails_without_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_tests(subset: tuple[str, ...]) -> list[str]:
        raise driver.GateFailure("the test subset collected no tests")

    monkeypatch.setattr(driver, "EVIDENCE_DIR", tmp_path)
    monkeypatch.setattr(driver, "collect_node_ids", no_tests)
    target = "src/sermon_crawler/domain/naming.py"
    assert driver.run_target(target, ("tests/domain/test_naming.py",)) == 1
    assert "GATE ERROR" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_main_runs_every_target_and_fails_if_any_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[str] = []
    first = driver.TARGETS[0][0]

    def fake_run_target(target: str, subset: tuple[str, ...]) -> int:
        ran.append(target)
        return 1 if target == first else 0

    monkeypatch.setattr(driver, "run_target", fake_run_target)
    monkeypatch.setattr(
        driver, "write_survivors_table", lambda evidence_dir: driver.EVIDENCE_DIR / "survivors.md"
    )
    assert driver.main([]) == 1
    assert ran == [target for target, _ in driver.TARGETS]  # a failure did not stop the rest


def test_main_refuses_an_unknown_target() -> None:
    assert driver.main(["src/sermon_crawler/domain/nowhere.py"]) == 2


def test_every_pytest_invocation_disables_testmon() -> None:
    """Under an active testmon a chunk can deselect the very test that kills a mutant."""
    assert driver.PYTEST_PREFIX == ["uv", "run", "pytest", "--no-testmon"]
    source = DRIVER_PATH.read_text(encoding="utf-8")
    assert source.count('"pytest"') == 1, "only PYTEST_PREFIX may spell out the pytest argv"
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/scripts -q`
Expected: FAIL. Loading `scripts/mutation_gate.py` raises `FileNotFoundError` at collection.

- [x] **Step 3: Implement the driver**

`scripts/mutation_gate.py`:

```python
"""Mutation gate for the pure core: pytest-gremlins, one domain module at a time (spec 8).

Run on demand (it is slow, and never part of the commit gate):

    uv run python scripts/mutation_gate.py [target ...]

Why a driver instead of a bare ``pytest --gremlins``: pytest-gremlins' coverage pre-scan
puts every selected test's node ID on one subprocess command line, and Windows caps a
command line near 32,767 characters. The non-live suite's node IDs already totalled 30,937
characters at the end of M1 (2026-10-02). This driver:

(a) collects each target's pinned test subset into node IDs, splits them into chunks under
    a character budget, runs pytest-gremlins once per chunk, and merges the results: a
    mutant is zapped if any chunk killed it;
(b) mutates one module per target against its pinned subset, highest-value module first;
(c) runs every requested target and reports all failures, rather than stopping at the first;
(d) writes each target's evidence and the known-survivors table under docs/mutation/.

Modelled on a sibling project's scripts/mutation_gate_run.py, whose failure modes it keeps
failing loudly: no tests collected, a parse that disagrees with pytest's own count, a chunk
that wrote no report, an unknown status, and a target with no mutants.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]

# (module, pinned test subset), highest value first (spec section 8): filenames, then
# passages. Not targets: domain/church.py yields no mutants; domain/sermon.py only copies
# validated fields, which the naming and positions tests already exercise.
TARGETS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("src/sermon_crawler/domain/naming.py", ("tests/domain/test_naming.py",)),
    ("src/sermon_crawler/domain/bible.py", ("tests/domain/test_bible.py",)),
    ("src/sermon_crawler/domain/positions.py", ("tests/domain/test_positions.py",)),
    ("src/sermon_crawler/domain/filters.py", ("tests/domain/test_filters.py",)),
)

CHAR_BUDGET = 20000  # headroom under Windows' ~32K limit for the plugin's fixed prefix

#: Every pytest this driver launches. ``--no-testmon`` is not optional: pyproject's addopts
#: enables testmon, and a narrowed chunk reports a killable mutant as survived.
PYTEST_PREFIX = ["uv", "run", "pytest", "--no-testmon"]

# pytest-gremlins always writes its JSON report to <rootdir>/coverage/gremlins/gremlins.json.
COVERAGE_DIR = REPO_ROOT / "coverage" / "gremlins"
FIXED_JSON_REPORT_PATH = COVERAGE_DIR / "gremlins.json"

# Committed evidence: compact per-target records and the survivors table.
EVIDENCE_DIR = REPO_ROOT / "docs" / "mutation"

# pytest-gremlins' status vocabulary, ranked so merging chunks never lets a weaker signal
# hide a stronger one: zapped anywhere is dead; survived anywhere beats error or timeout.
STATUS_RANK = {"zapped": 4, "survived": 3, "error": 2, "timeout": 1, "pardoned": 0}

# The only outcomes that pass. ``pardoned`` is an inline ``# gremlin: pardon[reason]``.
RESOLVED = frozenset({"zapped", "pardoned"})

COLLECTED_RE = re.compile(r"^(\d+) tests? collected")


class GateFailure(Exception):
    """The gate could not produce a trustworthy verdict."""


def _is_node_id(line: str) -> bool:
    """Collected node IDs are unindented and contain ``::``; tracebacks are indented."""
    return "::" in line and not line.startswith((" ", "\t"))


def parse_collected(stdout: str, returncode: int) -> list[str]:
    """The node IDs ``pytest --collect-only -q`` printed, checked against its own count."""
    if returncode != 0:
        msg = f"pytest --collect-only exited {returncode}"
        raise GateFailure(msg)
    node_ids = [line for line in stdout.splitlines() if _is_node_id(line)]
    if not node_ids:
        msg = (
            "the test subset collected no tests: a pinned test file has been renamed, "
            "moved, or deleted"
        )
        raise GateFailure(msg)
    declared: int | None = None
    for line in stdout.splitlines():
        match = COLLECTED_RE.match(line)
        if match:
            declared = int(match.group(1))
    if declared is None:
        msg = "pytest printed no 'N tests collected' line to check the parse against"
        raise GateFailure(msg)
    if declared != len(node_ids):
        msg = (
            f"parsed {len(node_ids)} node IDs but pytest collected {declared}: the "
            "--collect-only output format has changed, or the run deselected tests"
        )
        raise GateFailure(msg)
    return node_ids


def collect_node_ids(subset: Sequence[str]) -> list[str]:
    """Collect ``subset`` into concrete node IDs."""
    result = subprocess.run(
        [*PYTEST_PREFIX, *subset, "--collect-only", "-q"],
        capture_output=True,
        text=True,
        check=False,
        cwd=REPO_ROOT,
    )
    return parse_collected(result.stdout, result.returncode)


def chunk_node_ids(node_ids: Sequence[str], budget: int) -> list[list[str]]:
    """Split node IDs, in order, into chunks whose joined length stays within ``budget``."""
    chunks: list[list[str]] = []
    current: list[str] = []
    length = 0
    for node_id in node_ids:
        if current and length + len(node_id) + 1 > budget:
            chunks.append(current)
            current, length = [], 0
        current.append(node_id)
        length += len(node_id) + 1
    if current:
        chunks.append(current)
    return chunks


def read_chunk_report(path: Path, returncode: int) -> dict[str, Any]:
    """A chunk's report; a chunk that wrote none did not run, which is a failure."""
    if not path.exists():
        msg = f"pytest --gremlins exited {returncode} without writing {path}: the chunk did not run"
        raise GateFailure(msg)
    report: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return report


def run_chunk(target: str, node_ids: Sequence[str], report_dir: Path) -> dict[str, Any]:
    """Mutate ``target`` against one chunk of node IDs and keep a copy of its report."""
    report_dir.mkdir(parents=True, exist_ok=True)
    FIXED_JSON_REPORT_PATH.unlink(missing_ok=True)
    result = subprocess.run(
        [
            *PYTEST_PREFIX,
            "--gremlins",
            f"--gremlin-targets={target}",
            "--gremlin-report=json",
            *node_ids,
            "-q",
        ],
        check=False,
        cwd=REPO_ROOT,
    )
    report = read_chunk_report(FIXED_JSON_REPORT_PATH, result.returncode)
    (report_dir / "gremlins.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def merge_reports(reports: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """One result per mutant, keeping each mutant's strongest status across chunks."""
    by_id: dict[str, dict[str, Any]] = {}
    for report in reports:
        for result in report.get("results", []):
            status = result["status"]
            if status not in STATUS_RANK:
                msg = (
                    f"unknown gremlin status {status!r} for {result['gremlin_id']}: the "
                    "plugin's status vocabulary has changed"
                )
                raise GateFailure(msg)
            previous = by_id.get(result["gremlin_id"])
            if previous is None or STATUS_RANK[status] > STATUS_RANK[previous["status"]]:
                by_id[result["gremlin_id"]] = result
    merged = list(by_id.values())
    counts = dict.fromkeys(STATUS_RANK, 0)
    for result in merged:
        counts[result["status"]] += 1
    summary: dict[str, int] = {
        "total": len(merged),
        **counts,
        "unresolved": sum(n for status, n in counts.items() if status not in RESOLVED),
    }
    if summary["total"] != sum(counts.values()):
        msg = f"summary does not account for every mutant: {summary}"
        raise GateFailure(msg)
    return {"summary": summary, "results": merged}


def gate_verdict(summary: dict[str, int]) -> int:
    """0 only for a target that produced mutants and left none unresolved."""
    if summary["total"] == 0:
        return 1  # never mutated is not a clean sweep
    return 1 if summary["unresolved"] else 0


def write_evidence(target: str, merged: dict[str, Any], evidence_dir: Path) -> Path:
    """Write the committed record: counts plus every mutant not zapped, deterministically."""
    not_zapped = sorted(
        (
            {
                "gremlin_id": result["gremlin_id"],
                "status": result["status"],
                "line_number": result["line_number"],
                "operator": result["operator"],
                "description": result["description"],
            }
            for result in merged["results"]
            if result["status"] != "zapped"
        ),
        key=lambda entry: str(entry["gremlin_id"]),
    )
    record = {"target": target, "summary": merged["summary"], "not_zapped": not_zapped}
    evidence_dir.mkdir(parents=True, exist_ok=True)
    path = evidence_dir / f"{Path(target).stem}.json"
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_survivors_table(records: Sequence[dict[str, Any]]) -> str:
    """The known-survivors table (spec section 8 (d)) for every recorded target."""
    lines = [
        "# Known surviving mutants",
        "",
        "Generated by `scripts/mutation_gate.py`; do not edit. Each row is a mutant its",
        "module's pinned tests did not kill. Kill it with a test, or pardon it in the source",
        "with `# gremlin: pardon[reason]`.",
        "",
    ]
    rows = [
        (Path(record["target"]).name, entry)
        for record in records
        for entry in record["not_zapped"]
    ]
    if rows:
        lines += ["| Module | Line | Operator | Change | Status |", "|---|---|---|---|---|"]
        lines += [
            f"| {module} | {entry['line_number']} | {_cell(entry['operator'])} | "
            f"{_cell(entry['description'])} | {entry['status']} |"
            for module, entry in rows
        ]
    else:
        lines.append("No surviving mutants.")
    names = ", ".join(f"`{Path(record['target']).name}`" for record in records) or "none yet"
    lines += ["", f"Targets recorded: {names}."]
    return "\n".join(lines) + "\n"


def write_survivors_table(evidence_dir: Path) -> Path:
    """Regenerate ``survivors.md`` from every evidence file in ``evidence_dir``."""
    records = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(evidence_dir.glob("*.json"))
    ]
    evidence_dir.mkdir(parents=True, exist_ok=True)
    path = evidence_dir / "survivors.md"
    path.write_text(render_survivors_table(records), encoding="utf-8", newline="\n")
    return path


def run_target(target: str, subset: Sequence[str]) -> int:
    """Mutate one target against its pinned subset; 0 when it passes."""
    print(f"=== {target}\n    subset: {' '.join(subset)}")
    try:
        node_ids = collect_node_ids(subset)
        chunks = chunk_node_ids(node_ids, CHAR_BUDGET)
        print(f"    {len(node_ids)} tests in {len(chunks)} chunk(s)")
        out_dir = COVERAGE_DIR / Path(target).stem
        reports: list[dict[str, Any]] = []
        for index, chunk in enumerate(chunks):
            print(f"    chunk {index + 1}/{len(chunks)}: {len(chunk)} tests")
            reports.append(run_chunk(target, chunk, out_dir / f"chunk_{index}"))
        merged = merge_reports(reports)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "merged.json").write_text(json.dumps(merged, indent=2), encoding="utf-8")
        evidence = write_evidence(target, merged, EVIDENCE_DIR)
    except GateFailure as exc:
        print(f"GATE ERROR: {target}: {exc}", file=sys.stderr)
        return 1
    summary = merged["summary"]
    print(
        f"    {summary['total']} gremlins: {summary['zapped']} zapped, "
        f"{summary['survived']} survived, {summary['error']} error, "
        f"{summary['timeout']} timeout, {summary['pardoned']} pardoned"
    )
    print(f"    evidence: {evidence.relative_to(REPO_ROOT).as_posix()}")
    for result in merged["results"]:
        if result["status"] not in RESOLVED:
            print(
                f"    {result['status'].upper()} {result['gremlin_id']} "
                f"line {result['line_number']} {result['operator']}: {result['description']}"
            )
    verdict = gate_verdict(summary)
    print(f"    {'PASS' if verdict == 0 else 'FAIL'}: {target}")
    return verdict


def main(argv: Sequence[str]) -> int:
    """Run the requested targets (all, by default); 0 only if every one passed."""
    pinned = dict(TARGETS)
    requested = list(argv) or [target for target, _ in TARGETS]
    unknown = [target for target in requested if target not in pinned]
    if unknown:
        print(
            f"unknown target(s): {' '.join(unknown)}; choose from: {' '.join(pinned)}",
            file=sys.stderr,
        )
        return 2
    failed = [target for target in requested if run_target(target, pinned[target]) != 0]
    table = write_survivors_table(EVIDENCE_DIR)
    print(f"survivors table: {table.relative_to(REPO_ROOT).as_posix()}")
    if failed:
        print(f"GATE FAILED - {len(failed)} target(s): {' '.join(failed)}", file=sys.stderr)
        return 1
    print(f"GATE PASSED - {len(requested)} target(s), every mutant zapped or pardoned")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
```

- [x] **Step 4: Type-check the script and ignore the plugin's outputs**

In `pyproject.toml`, change `[tool.mypy]`'s `files = ["src", "tests"]` to `files = ["src", "tests", "scripts"]`. Append to `.gitignore`:

```text
# pytest-gremlins' working files; the committed evidence lives in docs/mutation/.
coverage/
.coverage
.coveragerc.gremlins
```

- [x] **Step 5: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/scripts -q`
Expected: PASS.

- [x] **Step 6: Run the gate, then commit**

```bash
git add scripts/mutation_gate.py tests/scripts pyproject.toml .gitignore
git commit -m "feat(scripts): add the chunked mutation-gate driver for the domain"
```

- [x] **Step 7: Run the mutation gate for real and record the evidence**

This step may take tens of minutes. Run it in the background and wait for it to finish:

Run: `uv run python scripts/mutation_gate.py`

Then read the output:

- **`GATE ERROR`** on any target (no tests collected, a chunk that wrote no report, and so on): this is a blocker. pytest-gremlins did not run as the driver expects on this machine. Stop and report the full output; do not commit evidence from a broken run.
- **`GATE PASSED`**: commit the evidence.
- **`GATE FAILED` with survivors**: this is a real result, not a blocker. M2's job is to build the gate and record what it finds (spec §8 (d)). Killing survivors is follow-up work, so do not change domain code or tests in this task. Commit the evidence, and list the survivor counts per module in the Resume State and in your report to the maintainer.

Run `uv run pre-commit run markdownlint-cli2 --files docs/mutation/survivors.md` to check the generated table passes markdownlint. If it fails, fix `render_survivors_table` (and its tests), re-run the gate for one target to regenerate the file, and continue.

```bash
git add docs/mutation
git commit -m "docs(mutation): record the first mutation-gate run over the domain"
```

- [x] **Step 8: Document the gate**

In `README.md`, append to the Development section:

````markdown
Mutation testing of the pure core is on demand, not part of the gate, and slow:

```bash
uv run python scripts/mutation_gate.py
```

It mutates each `domain/` module against its own tests and records the results in
`docs/mutation/`, including the table of known surviving mutants.
````

Run the gate, then commit:

```bash
git add README.md
git commit -m "docs: explain how to run the mutation gate"
```

---

> **As built (`4fa8a0d`):** matches plan. Later changed by `b77756c`: a corrupt or non-dict chunk report now fails the gate explicitly, `run_target` distinguishes a `GATE_ERROR` (2) from a failing target (1) so the survivors table isn't regenerated from stale evidence when a target errors, and a target named twice runs only once. By `12f079a`: a malformed gremlin result is a `GateFailure`. By `96ec6f8`: a chunk whose pytest exits non-zero is a `GateFailure` (the plugin zaps every mutant when the unmutated run is red), `merge_reports` checks every field the driver reads, `PYTEST_PREFIX` overrides the ini `addopts` so `--testmon` cannot reach the plugin's pre-scan, the survivors table names an unmutated target, and `GATE_ERROR` is now exit 3 (1 stays 'weak tests', 2 unknown target); `parse_collected` takes `stderr` as a third argument. Reason: review findings.

## Self-review against the spec

| Spec requirement | Task |
|---|---|
| §4 `archive/` package, layer rules | 2 (contracts), 3–5 |
| §4.1 `series_listing`, `parse_series_listing` | 5 |
| §4.3 `archived_urls` table and statuses | 1 |
| §5 step 0: credentials validated at start; conflicting flags | 2, 8 |
| §5 mode table, including `--dry-run` and the two exit-2 combinations | 6 (run level), 8 (CLI) |
| §5 step 6: URL set, dedup, pages-first order, concurrent with steps 4–5 | 6, 7 |
| §5 step 6: ledger skip, CDX check, no blind submit | 6 |
| §5 step 6: series freshness and its three edge cases | 7 |
| §5 step 6: SPN2 submit, poll, 15-minute pending, anonymous | 3, 4, 6 |
| §5 step 6: circuit breaker, deferred count | 4, 6 |
| §5 step 7: archive counters, slots available, daily cap hit | 6, 7 |
| §5 Ctrl+C during archiving | 6 |
| §5.3 `.env`, `.env.example`, keys never logged | 2, 3, 6, 8 |
| §5.4 user status, `min(3, available)`, 6/min and 2/min | 4, 6 |
| §6 E24–E30, E33–E35 (one test each, named after the row) | 6, 7 |
| §8 fixtures: CDX hit/miss, SPN2 statuses, user status, snapshots | 3, 5 |
| §8 run-level tests (mode table, idempotence, dedup, order, pacing, cap, ledger, freshness) | 6, 7 |
| §8 live test stays off the Wayback Machine | 8 |
| §8 manual checklist: Wayback snapshots | 8 |
| §8 mutation-gate driver (a)–(d) | 9 |

## Divergence index

<!-- generated by plan_map.py --write-index; do not edit -->

| Task | SHA | Divergence |
|---|---|---|
| 6 | `8c4f6ee` | `_saved()` drops its unused `job` parameter; `run.py` unwraps a single-exception `ExceptionGroup` from the TaskGroup, `archive_step` setup and slot read are guarded as E32, and `require_wayback` checks `Deps.wayback` before any step starts; reason: review finding (crashes surfaced as ExceptionGroup and an archive crash could cancel downloads). Later changed by `7701a03`: crash logging moves to a shared `ctx.log.unexpected()` helper and unreadable-page catches narrow from `httpx.HTTPError` to a shared `_UNREADABLE` tuple; by `13d4063`: the Ctrl+C message in `run.py` now depends on which steps were running, via a new `_interrupted_line()` helper, and `downloads.py`'s E32 logging also moves to `ctx.log.unexpected()`. By `6cd4f68`: the archive and download workers run under `asyncio.TaskGroup` instead of `asyncio.gather` (the `gather` code above is superseded), so a failing error handler cancels its siblings before the `Ledger` closes under them; new `app/crashes.py` (`crashes_of`, `sole_crash`) reads the groups, `run.py` gains `_record_crash` and the CLI prints each crash leaf by leaf, `RunContext` gains `downloads_started` and `archive_started`, and the cap guards that the TaskGroup made redundant are removed; reason: review finding (`gather` left siblings running against a closed ledger). Later changed by the round-2 fix: `_record_crash` logs per crash, work a failed worker left unstarted counts as deferred, and `downloads_started` clears when the download step finishes. |
| 7 | `b6a0de6` | the fitness test is `ast`-based, not the regex `rows_with_tests()` prescribed above; reason: review finding (a comment, docstring, nested def or skipped test satisfied an E-row; `afadf96`, hardened in the round-2 fix to cover `from pytest import mark`, class, annotated and augmented `pytestmark`, `live`, an empty `parametrize` and an opening `pytest.skip`). Later changed by `7701a03`: the live series page read's exception catch narrows from `httpx.HTTPError` to the shared `_UNREADABLE` tuple, and its crash logging also moves to `ctx.log.unexpected()`. |

## Resume State

- Last completed task: Task 9: The mutation-gate driver
- Commit SHA: 61cadca
- Checkboxes: 67/67 ticked
- Next task: none; M2 complete (next milestone is M3, multi-church extension)
- Known-failing tests / caveats: Work is on `main` (policy in .claude/exec.json). Full non-live suite 566 passed. Mutation gate over domain/: GATE PASSED, 0 survivors (naming 0/42, bible 0/17, positions 0/2, filters 0/31). After the 9 tasks a cleanup wave (commits 55ae307..61cadca) fixed 31 deferred Minor review findings; 2 were left with reasons (archive_step still reads available_slots with no jobs, to keep the 'Capture slots available' line; PENDING/STATUS_UNKNOWN series saves count as series_resaved). Open: Decision 2 (anonymous SPN2 submissions) is verified only by the manual checklist item in docs/manual-checklist.md; no live Wayback run was made. SESSION_LIMIT_MAX_RESUBMITS=10 was chosen by the implementer. Out-of-scope notes: .env read as utf-8 not utf-8-sig; resolve.py/loud_wordpress.py hand-roll E32 logging; merge_reports assumes well-formed entries. No whole-branch review was run: run /review-will.
