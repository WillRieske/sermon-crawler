# Sermon Crawler M3 (Church Config, Adapter Registry, `sermons add`, Leak Guard) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Execution order:** Tasks run strictly in document order, 1 to 9. Each task's "Consumes" line names the earlier tasks whose symbols or files it uses, but a task may also depend on the committed state earlier tasks leave (Task 4 on Task 1's edit, Task 8 on Tasks 1–7, Task 9 on Task 8). Do not run tasks out of order or in parallel.

**Goal:** Move churches out of the code into a local `churches.toml`, behind an adapter registry with a `sermons add <url>` command that recognizes Loud WordPress sites; widen the domain for other platforms (string ids, optional series, audio format) with a migrated `state.db`; and add the leak guard that keeps church names out of new tracked files.

**Architecture:** The domain gains `AudioFormat`, string ids, an optional series, and natural-id ordering, and stays pure. `sources/protocol.py` gains the adapter contract (`Adapter`, `Homepage`, `Detection`, `NotDetected`). The Loud modules move into an adapter package `sources/loud/` with an Options model and a detector. `sources/registry.py` lists the adapters, and `sources/church_config.py` loads and validates `churches.toml` into `ConfiguredChurch` values and renders new entries. `app/add.py` runs the `add` flow. `storage/ledger.py` gets a schema version and a one-transaction migration. `scripts/leak_guard.py` holds the leak guard, which a fitness test and a pre-commit hook both run.

**Tech Stack:** Python 3.12 (`tomllib` from the standard library), uv, httpx (async), pydantic v2, selectolax, mutagen, structlog, psutil, python-dotenv; pytest, pytest-asyncio, pytest-xdist, hypothesis, import-linter, ruff, mypy (strict), pre-commit, gitlint. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-10-02-sermon-crawler-multi-church-design.md` (the extension spec, "ext §N" below), which extends `docs/superpowers/specs/2026-10-01-sermon-crawler-design.md` (the base spec, "base §N"). This plan is milestone **M3**: ext §3 (domain changes and the state migration), ext §4 (church config, adapter registry, `sermons add` with Loud detection only, CLI changes except `--transcode-wav`), the import-linter contract from ext §5 and §9, ext §8.2 (the leak guard and its baseline), the M3 rows of ext §9, and error rows E36–E42 and E54. It builds on the finished M2 code (`docs/superpowers/plans/2026-10-02-sermon-crawler-m2.md`, version 0.2.0). Out of scope here: the Rock RMS adapter, format detection, and wav/m4a tagging (M4); podcast RSS and `--transcode-wav` (M5); synthetic fixtures, the public split, and the README rewrite (M6).

## Global Constraints

- Everything in the M1 and M2 plans' Global Constraints still holds: Python 3.12, mypy strict over `src`, `tests`, and `scripts`, domain purity, 100-character lines, and conventional commits of 12–100 characters.
- The domain imports only the standard library and itself (`tests/fitness/test_domain_purity.py`). It never imports pydantic, so `Church` stays `slug`, `name`, `base_url` (Decision 1).
- Adapters never import each other. They live in their own packages under `sources/` and may import `sources.protocol`, `domain`, and the shared top-level modules (`clock`, `config`, `http`, `issues`).
- Ids are strings: `SermonKey.sermon_id`, `Series.id`, `Speaker.id`, `SermonDraft.id`. Loud ids are the WordPress id as decimal digits (`"1234"`).
- Ordering inside a series is `(sermon date, published, natural(id))`, with `None` sorting last. `natural` compares ASCII digit runs as numbers.
- `AudioFormat`: `MP3` (`.mp3`), `WAV` (`.wav`), `M4A` (`.m4a`). In M3 every download is recorded as `MP3`; format detection is M4.
- `state.db`: `PRAGMA user_version` 0 is the M1/M2 layout and 1 is M3's. Migration runs in one transaction. A newer version is E54 (exit 2).
- The catalog cache `SCHEMA_VERSION` becomes **2**.
- `churches.toml` is read from the working directory, or from `--config PATH`, a top-level option given before the command (`sermons --config x.toml fetch ...`). It is gitignored. `churches.example.toml` is committed.
- Config errors happen before any network access: E36 missing (exit 2), E37 invalid (exit 2), E38 unknown `--church` (exit 2).
- `sermons add <url> [--slug S] [--name N] [--dry-run]`: E39 unreachable (exit 1), E40 nothing detected (exit 1), E41 slug taken (exit 2), E42 file invalid after the append, original bytes restored (exit 1).
- Loud detection probe: `GET <origin>/wp-json/wp/v2/loud_sermon?per_page=1` answers 200 with a JSON list.
- Tests and new committed files name **invented** churches only (`Grace Fellowship`, `grace-fellowship`, `https://grace.example.org`). Existing tests that use `tests.factories.CHURCH` keep it; M6 replaces it.

**The gate** (from the repo root; every task ends by running it). It is unchanged from M2:

```bash
uv run ruff format . && uv run ruff check --fix . && uv run lint-imports && uv run mypy && uv run pytest --no-testmon -n auto -q -m "not live"
```

## Decisions this plan makes

The spec leaves the following open, or says something the code does not support. Each is settled here. The task that implements a decision repeats its reason.

1. **`Church` does not gain `adapter` and `options`.** Ext §4.2 says it should, but `options` is a pydantic model and the domain may not import pydantic. A `ConfiguredChurch(church, adapter, options)` in `sources/church_config.py` carries them instead, with a `make_source(client, clock)` method.
2. **The adapter contract lives in `sources/protocol.py`.** `Adapter`, `Homepage`, `Detection`, and `NotDetected` sit beside `SermonSource`. `sources/registry.py` imports each adapter package. If the contract lived in `registry.py`, every adapter importing it would create an import cycle.
3. **A detector returns `Detection | NotDetected`, not `Detection | None`,** and it takes a `Clock`. E40 must "list each check and why it failed", so a detector has to say why. The clock is what `request_with_retry` needs.
4. **`Detection` carries no name.** Every detector would propose the name the same way (`og:site_name`, else `<title>`), so `add` proposes it once from the homepage (`sources/homepage.py`).
5. **The Loud modules move into a package**: `sources/loud_api.py` → `sources/loud/api.py`, `sources/loud_html.py` → `sources/loud/pages.py`, and `sources/loud_wordpress.py` → `sources/loud/source.py`. The import-linter `independence` contract needs each adapter to be one package, and M4's Rock adapter follows the same shape. `lint-imports` was checked on 2026-10-15 and accepts an independence contract with a single module.
6. **The passage cleaner already normalizes en and em dashes** (`domain/bible.py` `_PUNCTUATION` covers U+2010–U+2015). Ext §3.4 therefore gets tests only, no code change.
7. **The "fixture-pinned" natural-ordering check** (ext §9) uses the M1 Loud test sites and position tests, which keep their expected positions with string ids. A hypothesis property proves that natural order equals numeric order for every decimal id, and a Loud site test pins two same-date sermons whose ids differ in digit count (`999` before `1000`). No real-site capture is added.
8. **The index `format` column holds the downloaded file's format from `downloads`,** and is empty for a sermon not yet downloaded. The column goes after `filename`. An index written before M3, without the column, still reads (its rows get an empty `format`), so the first M3 run does not hit E22.
9. **E54 is checked at the start of a run.** When `state.db` exists, the run opens it once after taking the lock, which migrates an older database and refuses a newer one before any network access. A dry run on a library with no `state.db` still creates none.
10. **The `downloads.format` column has a `CHECK`** limiting it to `mp3`, `wav`, and `m4a`, like `archived_urls.status`.
11. **Slugs and names are validated** (E37). A slug must match `[a-z0-9]+(-[a-z0-9]+)*`, because it becomes a file name (`catalog/<slug>.json`) and a bare TOML key. A name must be a legal library folder name: unchanged by `sanitize_field`. No two churches may share a name, because the library folder is named after the church. `sermons add` applies the same rules to `--slug` and `--name` and exits 2 before any network access.
12. **`churches.toml` may have a UTF-8 BOM** (Notepad writes one); it is read as `utf-8-sig`. A file with no `[churches]` table is valid and configures nothing.
13. **`add` normalizes its URL.** A URL with no scheme gets `https://`. The church's `url` is the origin (scheme and host) of the homepage's final URL after redirects. A value that is not a web address exits 2.
14. **`add` creates `churches.toml` when it is missing** (E36 tells the user to run `add`), checks an existing file before any network access (E37, exit 2), and keeps a CRLF file CRLF.
15. **TOML entries are written by a small renderer in `church_config.py`,** not a new dependency. It escapes `"`, `\`, and control characters (including U+007F, which TOML forbids raw). Option values may be `str`, `int`, or `bool`.
16. **Leak-guard needles include word-joining variants.** A slug or name also matches with its words joined by a hyphen, an underscore, a space, or nothing, so the existing `tests/fixtures/grace_fellowship/` path is caught. The guard reads `churches.toml` with `tomllib` alone, without validating it, so it works even when the config is invalid for the CLI.
17. **One exception to "fitness tests may not be skipped":** a fitness test marked `local_config` may skip. Ext §8.2 requires the real-repo leak scan to skip in CI, where there is no `churches.toml`, and `tests/fitness/conftest.py` would otherwise turn that skip into a failure. Every other fitness test still fails closed.
18. **The error-row fitness test reads both specs.** Rows E43–E53 belong to M4 and M5 and are listed as pending. The test fails if a pending row already has a test, so each later milestone must remove its rows from the pending set.
19. **The leak-guard core is `scripts/leak_guard.py`**, run by the pre-commit hook (on the staged files) and imported by the fitness test (on every tracked file), so both run the same check. The baseline is generated once in Task 8, after every other M3 file exists.
20. **Live smoke tests per configured church** (ext §8.4) are not in M3; the milestone table gives M3 no adapter beyond Loud. M3 keeps the existing live tests working by writing a Loud entry into their temporary `churches.toml`.

## File map

```text
.gitignore                         + churches.toml, local/ (Task 5)
.importlinter                      + adapters-are-independent contract (Task 4)
.pre-commit-config.yaml            + leak-guard hook (Task 8)
churches.example.toml              commented example per adapter (Task 5)
pyproject.toml                     + local_config marker (Task 8)
README.md, docs/manual-checklist.md   config, add, format column, leak guard (Task 9)
scripts/leak_guard.py              needles, scan, baseline check, hook entry point (Task 8)
src/sermon_crawler/
  domain/audio.py                  AudioFormat (Task 2)
  domain/sermon.py                 str ids (Task 1); optional series/published/position (Task 2)
  domain/positions.py              natural_key, natural ordering (Task 1); no-series drafts (Task 2)
  domain/naming.py                 fmt parameter, no-series field (Task 2)
  domain/filters.py                no-series sermons (Task 2)
  issues.py, app/run_log.py        sermon_id: str | None (Task 1)
  app/context.py                   filename_for(sermon, fmt) (Task 2)
  app/archiving.py                 str sermon_id (Task 1); no series page without a series (Task 2)
  app/downloads.py                 MP3 filenames, record the format (Tasks 2, 3)
  app/indexing.py                  format from the ledger (Task 3)
  app/run.py                       ledger check at start, E54 (Task 3)
  app/add.py                       `sermons add` (Task 6)
  cli.py                           --config, churches, E36-E38 (Task 5); add (Task 6)
  sources/protocol.py              + Adapter, Homepage, Detection, NotDetected (Task 4)
  sources/loud/__init__.py         ADAPTER (Task 4)
  sources/loud/api.py              moved from sources/loud_api.py (Task 4)
  sources/loud/pages.py            moved from sources/loud_html.py (Task 4)
  sources/loud/source.py           moved from sources/loud_wordpress.py; str ids (Tasks 1, 4)
  sources/loud/options.py          NAME, LoudOptions (Task 4)
  sources/loud/detect.py           detect (Task 4)
  sources/registry.py              ADAPTERS (Task 4)
  sources/churches.py              deleted (Task 5)
  sources/church_config.py         load/parse/validate, ConfiguredChurch, E36/E37 (Task 5);
                                   render_entry, toml_string, appended (Task 6)
  sources/homepage.py              normalize_url, fetch_homepage, propose_slug/name (Task 6)
  storage/atomic.py                + write_atomic_bytes (Task 6)
  storage/catalog_cache.py         str ids (Task 1); schema 2, nullable fields (Task 2)
  storage/index_file.py            natural id sort (Task 1); no-series rows (Task 2);
                                   format column, legacy read (Task 3)
  storage/ledger.py                str ids (Task 1); user_version, migration, format, E54 (Task 3)
  storage/tagger.py                no-series tags (Task 2)
tests/
  factories.py, fakes.py           str ids (Task 1); optional series (Task 2)
  domain/test_audio.py             (Task 2)
  sources/test_loud_detect.py, sources/test_registry.py, sources/test_protocol.py   (Task 4)
  sources/test_church_config.py    (Tasks 5, 6)
  sources/test_homepage.py         (Task 6)
  sources/test_churches.py         deleted (Task 5)
  app/test_add.py                  (Task 6)
  app/test_run_state.py            migration and E54 at run level (Task 3)
  fitness/test_error_rows_have_tests.py   both specs, pending rows (Task 7)
  fitness/test_no_church_leaks.py, fitness/leak_baseline.txt, fitness/conftest.py   (Task 8)
  existing domain, storage, sources, app, cli, and live tests   updated where noted
```

New test directories get an empty `__init__.py`, as in M1. M3 adds none: every new test file goes in an existing directory.

**How to find every call site a type change breaks.** Tasks 1–3 change signatures that many tests use. After each source change, run `uv run mypy`. Strict mypy flags every `int` id passed where a `str` is expected, every missing `fmt` argument, and every `Series | None` used without a check. Fix each one as the task describes. Values that mypy sees as `Any`, such as log entries read back from JSON, are not flagged; the test run finds those.

---

### Task 1: String ids and natural-id ordering

Ext §3.1: ids become strings so Rock slugs and RSS guids fit, and natural ordering keeps every existing Loud position unchanged. The ledger column stays `INTEGER` until Task 3. Until then SQLite stores the text `"10002"` in that `INTEGER`-affinity column as the integer 10002 and compares a text parameter numerically, so lookups keep working. `owner_of` converts the stored value back to text.

**Files:**

- Modify: `src/sermon_crawler/domain/sermon.py`, `src/sermon_crawler/domain/positions.py`
- Modify: `src/sermon_crawler/issues.py`, `src/sermon_crawler/app/run_log.py`, `src/sermon_crawler/app/archiving.py`
- Modify: `src/sermon_crawler/sources/loud_wordpress.py`
- Modify: `src/sermon_crawler/storage/catalog_cache.py`, `src/sermon_crawler/storage/ledger.py`, `src/sermon_crawler/storage/index_file.py`
- Modify: `tests/factories.py`, `tests/fakes.py`, and every test that mypy or the suite flags (see "How to find every call site" above)
- Test: `tests/domain/test_positions.py`, `tests/sources/test_loud_wordpress.py`, `tests/storage/test_index_file.py`

**Interfaces:**

- Consumes: the M2 domain and adapters.
- Produces: `SermonKey(church: str, sermon_id: str)`; `Series.id: str`; `Speaker.id: str`; `SermonDraft.id: str`.
- Produces: `natural_key(text: str) -> NaturalKey` and `NaturalKey = tuple[tuple[str, int], ...]` in `sermon_crawler.domain.positions`.
- Produces: `IssueLog.error/warning(..., sermon_id: str | None = None, ...)`; `RunLog.error/unexpected/warning` likewise; `ArchiveJob.sermon_id: str | None`.
- Produces: `tests.fakes.audio_url_for(sermon_id: str) -> str`; `FakeSource(..., audio: dict[str, str | BaseException] | None)`; `FakeSource.resolved: list[str]`; `Issue.sermon_id: str | None`.
- Produces: `tests.factories.make_draft(*, id: str = "10002", ...)`; `SERIES_ONE.id == "501"`; `PASTOR_E.id == "31"`.

- [x] **Step 1: Write the failing tests**

Add to `tests/domain/test_positions.py`, and import `natural_key` from `sermon_crawler.domain.positions` beside `assign_positions`:

```python
def test_ids_with_more_digits_sort_later_on_a_tie() -> None:
    day = dt.date(2025, 9, 28)
    published = dt.datetime(2025, 9, 29, 9, 0)
    drafts = [make_draft(id=i, date=day, published=published) for i in ("10", "9", "100")]
    assert [s.id for s in assign_positions(drafts)] == ["9", "10", "100"]


def test_natural_key_compares_digit_runs_as_numbers() -> None:
    names = ["part-10", "part-2", "intro", "part-2b"]
    assert sorted(names, key=natural_key) == ["intro", "part-2", "part-2b", "part-10"]


@given(st.lists(st.integers(min_value=0, max_value=10**12), unique=True))
def test_natural_order_of_decimal_ids_is_numeric_order(ids: list[int]) -> None:
    """Every Loud id is decimal digits, so string ids keep every M1 position (ext spec 3.1)."""
    assert sorted(map(str, ids), key=natural_key) == [str(i) for i in sorted(ids)]
```

Add to `tests/sources/test_loud_wordpress.py`:

```python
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
```

In the same file, change the speaker assertion in `test_builds_the_catalog_with_preached_dates_and_positions` to `Speaker(id="31", name="Example Pastor E", slug="example-pastor-e")`, and add `assert light.id == "10002"` and `assert light.series.id == "501"` after it.

Add to `tests/storage/test_index_file.py`:

```python
def test_rows_with_text_ids_sort_naturally() -> None:
    rows = [row(sermon_id="b-10"), row(sermon_id="b-2"), row(sermon_id="a")]
    assert [r.sermon_id for r in merge_rows({}, rows)] == ["a", "b-2", "b-10"]
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/domain/test_positions.py tests/sources/test_loud_wordpress.py tests/storage/test_index_file.py -q`
Expected: FAIL. `natural_key` cannot be imported, the new Loud test gets integer ids, and `"b-10"` sorts before `"b-2"`.

- [x] **Step 3: Make ids strings in the domain**

In `src/sermon_crawler/domain/sermon.py`, change the four id annotations and nothing else:

```python
class SermonKey(NamedTuple):
    """Identifies a sermon across churches; site ids are only unique within one site."""

    church: str
    sermon_id: str
```

Change `Series.id: int` to `id: str`, `Speaker.id: int` to `id: str`, and `SermonDraft.id: int` to `id: str`.

Replace `src/sermon_crawler/domain/positions.py` with:

```python
"""A sermon's place in its series (spec section 3.1; extension spec section 3.1)."""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from collections.abc import Iterable

from sermon_crawler.domain.sermon import Sermon, SermonDraft

_DIGIT_RUNS = re.compile(r"([0-9]+)")

NaturalKey = tuple[tuple[str, int], ...]


def natural_key(text: str) -> NaturalKey:
    """Sort key comparing runs of ASCII digits as numbers: ``"9" < "10"``, ``"a-2" < "a-10"``.

    Splitting on a captured pattern alternates text and digit runs, so a given index always
    holds the same kind of part and the pairs compare like with like. Strings that differ only
    in leading zeros (``"07"``, ``"7"``) get equal keys; callers add the raw text as a last
    tie-break.
    """
    parts = _DIGIT_RUNS.split(text)
    return tuple((part, 0) if i % 2 == 0 else ("", int(part)) for i, part in enumerate(parts))


def sermon_sort_key(sermon: Sermon) -> tuple[dt.date, int, NaturalKey, str]:
    """Order sermons by date, then position, then id."""
    return (sermon.date, sermon.position, natural_key(sermon.id), sermon.id)


def assign_positions(drafts: Iterable[SermonDraft]) -> list[Sermon]:
    """Number each series' sermons from 1 by (sermon date, publish time, id).

    Positions are computed over whatever drafts are passed in, which callers must make
    the whole catalog, never a filtered subset, so a number never depends on filters.
    """
    by_series: dict[str, list[SermonDraft]] = defaultdict(list)
    for draft in drafts:
        by_series[draft.series.id].append(draft)
    placed: list[Sermon] = []
    for group in by_series.values():
        ordered = sorted(group, key=lambda d: (d.date, d.published, natural_key(d.id), d.id))
        placed.extend(d.placed(i, len(ordered)) for i, d in enumerate(ordered, start=1))
    return sorted(placed, key=sermon_sort_key)
```

- [x] **Step 4: Make log ids strings**

In `src/sermon_crawler/issues.py`, change both `sermon_id: int | None = None` parameters to `sermon_id: str | None = None`. In `src/sermon_crawler/app/run_log.py`, make the same change in `error`, `unexpected`, and `warning`, and in `_record`'s `sermon_id: int | None` parameter. In `src/sermon_crawler/app/archiving.py`, change `ArchiveJob.sermon_id: int | None` to `sermon_id: str | None`.

- [x] **Step 5: Give Loud sermons string ids**

In `src/sermon_crawler/sources/loud_wordpress.py`, the WordPress API still returns integers, so `ApiSermon.id: int` and `ApiTerm.id: int` stay. Convert where domain objects and log entries are made:

- `_log_unexpected(log: IssueLog, exc: Exception, sermon_id: str, url: str)`.
- In `_safely`, call `_log_unexpected(log, exc, str(api.id), _canonical_or_raw(api.link))`.
- In `_safely_dated`, call `_log_unexpected(log, exc, str(pending.api.id), pending.url)`.
- In `_pending`, add `sermon_id = str(api.id)` as the first line and pass `sermon_id=sermon_id` in each of its four `log.error`/`log.warning` calls. Build `Speaker(id=str(term.id), ...)` and `Series(id=str(series_term.id), ...)`.
- In `_dated`, pass `sermon_id=str(pending.api.id)` to both log calls and build `SermonDraft(church=self.church, id=str(pending.api.id), ...)`.

- [x] **Step 6: Store and read string ids**

In `src/sermon_crawler/storage/catalog_cache.py` `_decode`, read ids as text: `id=str(item["id"])`, `Series(id=str(series["id"]), ...)`, and `Speaker(id=str(speaker["id"]), ...)`. `_encode` needs no change, because it now writes strings. Task 2 bumps the schema version.

In `src/sermon_crawler/storage/ledger.py` `owner_of`, return `SermonKey(church, str(row[0]))`.

In `src/sermon_crawler/storage/index_file.py`, add `from sermon_crawler.domain.positions import natural_key`. In `build_row`, write `sermon_id=sermon.id`. In `merge_rows`, sort with:

```python
    return sorted(
        merged.values(),
        key=lambda r: (r.date, _number(r.position), natural_key(r.sermon_id), r.sermon_id),
    )
```

- [x] **Step 7: Update the shared test helpers**

In `tests/factories.py`: `SERIES_ONE = Series(id="501", ...)`, `PASTOR_E = Speaker(id="31", ...)`, and `make_draft(*, id: str = "10002", ...)`.

In `tests/fakes.py`: `Issue.sermon_id: str | None`; both `RecordingIssueLog` methods take `sermon_id: str | None = None`; `def audio_url_for(sermon_id: str) -> str`; `FakeSource.__init__(..., audio: dict[str, str | BaseException] | None = None, ...)`; and `self.resolved: list[str] = []`.

- [x] **Step 8: Fix every remaining call site**

Run `uv run mypy` and fix each error it reports in `tests/`. The usual fixes:

- `make_draft(id=3)` becomes `make_draft(id="3")`, `Series(id=503, ...)` becomes `Series(id="503", ...)`, `Speaker(id=1, ...)` becomes `Speaker(id="1", ...)`, and `SermonKey("grace-fellowship", 10002)` becomes `SermonKey("grace-fellowship", "10002")`. `audio={10002: ...}` dictionaries get string keys.
- In `tests/domain/test_positions.py`, both strategies' `id=st.integers(1, 10**6)` become `id=st.integers(1, 10**6).map(str)`: `_drafts` (used by `test_positions_number_each_series_without_gaps_in_any_input_order`) and `_with_publish_times`. mypy cannot flag either, because `st.builds` types its keyword arguments as `Any`; an `int` id would fail at run time in `natural_key` with a `TypeError`. In `test_positions_follow_date_then_published_then_id_within_a_series`, compare ids naturally: `keys = [(by_id[s.id].date, by_id[s.id].published, natural_key(s.id)) for s in in_position_order]`. Sorting the raw strings would put `"10"` before `"9"`.
- In `tests/test_live.py`, `_assert_run_succeeded(..., sermon_id: str)`. The calls pass `sermon_id="10003"` and `sermon_id="10002"`. `_ledger_rows` returns `list[tuple[str, str]]`, built as `(str(sermon_id), str(filename))`, and its assertion becomes `[("10003", mp3.name)]`.

Then run `uv run pytest --no-testmon -n auto -q -m "not live"`. A failure that compares a log entry's `sermon_id` (read back from JSON) with an integer is a remaining call site. Change the expected value to the string, e.g. `entry["sermon_id"] == "10002"`.

- [x] **Step 9: Run the gate**

Run the gate command from Global Constraints.
Expected: PASS, including the five new tests.

- [x] **Step 10: Commit**

```bash
git add src tests
git commit -m "refactor: make sermon, series, and speaker ids strings"
```

> **As built (`3a2afa9`):** matches plan.

---

### Task 2: Optional series, publish time, and position; `AudioFormat` in filenames and tags

Ext §3.1–§3.4. A sermon may have no series (RSS without patterns, M5) and no publish time (every adapter but Loud). A filename takes its extension from an `AudioFormat`. The catalog cache changes shape, so its schema version is bumped and every M2 cache rebuilds once.

**Files:**

- Create: `src/sermon_crawler/domain/audio.py`, `tests/domain/test_audio.py`
- Modify: `src/sermon_crawler/domain/sermon.py`, `positions.py`, `naming.py`, `filters.py`
- Modify: `src/sermon_crawler/app/context.py`, `app/downloads.py`, `app/indexing.py`, `app/run.py`, `app/archiving.py`
- Modify: `src/sermon_crawler/storage/catalog_cache.py`, `storage/index_file.py`, `storage/tagger.py`
- Modify: `tests/factories.py`, `tests/fakes.py`, and the call sites mypy flags
- Test: `tests/domain/test_sermon.py`, `test_positions.py`, `test_naming.py`, `test_filters.py`, `test_bible.py`; `tests/storage/test_catalog_cache.py`, `test_index_file.py`, `test_tagger.py`; `tests/app/test_run_archive.py`, `test_run_downloads.py`, `test_run_index.py` (the last two only for the `EXTENSION` import, Step 9)

**Interfaces:**

- Consumes: Task 1's string ids, `natural_key`, and `NaturalKey`.
- Produces: `AudioFormat` (`sermon_crawler.domain.audio`), an `Enum` with `MP3 = "mp3"`, `WAV = "wav"`, `M4A = "m4a"`, and the property `extension -> str` (`".mp3"`).
- Produces: `SermonDraft.published: dt.datetime | None`; `SermonDraft.series: Series | None`; `SermonDraft.placed(position: int | None, series_size: int | None) -> Sermon`; `Sermon.position: int | None`; `Sermon.series_size: int | None`. A `Sermon` raises `ValueError` unless its position and series size are both set when it has a series, and both `None` when it has none.
- Produces: `build_filename(sermon: Sermon, fmt: AudioFormat, *, directory_length: int, max_path: int = MAX_PATH_CHARS) -> Filename`. `naming.EXTENSION` is removed.
- Produces: `RunContext.filename_for(sermon: Sermon, fmt: AudioFormat) -> Filename`.
- Produces: catalog cache `SCHEMA_VERSION = 2`.
- Produces: `tests.factories.make_draft(*, published: dt.datetime | None | Literal["day after"] = "day after", series: Series | None = SERIES_ONE, ...)` and `make_sermon(*, position: int | None = 7, series_size: int | None = 7, ...)`.

- [x] **Step 1: Let the factory build sermons without a series or publish time**

In `tests/factories.py`, replace the `typing` import with `from typing import Any, Literal`, and change `make_draft` and `make_sermon`:

```python
def make_draft(
    *,
    id: str = "10002",
    slug: str = "example-sermon-thirty-six",
    title: str = "Example Sermon Thirty Six",
    date: dt.date = dt.date(2025, 9, 28),
    published: dt.datetime | None | Literal["day after"] = "day after",
    series: Series | None = SERIES_ONE,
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
        published=(
            dt.datetime.combine(date + dt.timedelta(days=1), dt.time(9, 0))
            if isinstance(published, str)
            else published
        ),
        series=series,
        speaker=speaker,
        passages=tuple(parse_passage(text) for text in passages),
        page_url=f"{church.base_url}/sermons/{slug}/",
    )


def make_sermon(
    *, position: int | None = 7, series_size: int | None = 7, **overrides: Any
) -> Sermon:
    return make_draft(**overrides).placed(position, series_size)
```

`published=None` used to mean "the default time". It now means "no publish time". Run `grep -rn "published=None" tests` and drop the argument from any call that relied on the old meaning. On 2026-10-15 there were none.

- [x] **Step 2: Write the failing domain tests**

Create `tests/domain/test_audio.py`:

```python
from sermon_crawler.domain.audio import AudioFormat


def test_each_format_has_its_extension() -> None:
    assert [(f.value, f.extension) for f in AudioFormat] == [
        ("mp3", ".mp3"),
        ("wav", ".wav"),
        ("m4a", ".m4a"),
    ]


def test_every_extension_is_as_long_as_mp3s() -> None:
    """So the path budget, and every truncation, is the same for each format (ext spec 3.2)."""
    assert {len(f.extension) for f in AudioFormat} == {4}
```

Add to `tests/domain/test_sermon.py`, importing `pytest`, `Series` from `sermon_crawler.domain.sermon`, and `SERIES_ONE` and `make_draft` from `tests.factories` where they are not already imported:

```python
def test_a_sermon_without_a_series_has_no_position() -> None:
    sermon = make_draft(series=None).placed(None, None)
    assert (sermon.series, sermon.position, sermon.series_size) == (None, None, None)


@pytest.mark.parametrize(
    ("series", "position", "size"),
    [(None, 1, 1), (None, None, 1), (SERIES_ONE, None, None), (SERIES_ONE, 1, None)],
)
def test_position_and_size_go_with_a_series_and_only_with_one(
    series: Series | None, position: int | None, size: int | None
) -> None:
    with pytest.raises(ValueError, match="series"):
        make_draft(series=series).placed(position, size)
```

Add to `tests/domain/test_positions.py`:

```python
def test_a_sermon_without_a_series_gets_no_position_and_sorts_after_numbered_ones() -> None:
    day = dt.date(2025, 9, 28)
    loose = make_draft(id="1", date=day, series=None)
    numbered = make_draft(id="2", date=day)
    placed = assign_positions([loose, numbered])
    assert [(s.id, s.position, s.series_size) for s in placed] == [("2", 1, 1), ("1", None, None)]


def test_a_missing_publish_time_sorts_after_a_known_one() -> None:
    day = dt.date(2025, 9, 28)
    drafts = [
        make_draft(id="1", date=day, published=None),
        make_draft(id="2", date=day, published=dt.datetime(2025, 9, 29, 9, 0)),
    ]
    assert [s.id for s in assign_positions(drafts)] == ["2", "1"]


def test_sermons_without_publish_times_order_by_id() -> None:
    day = dt.date(2025, 9, 28)
    drafts = [make_draft(id=i, date=day, published=None) for i in ("b-10", "b-2")]
    assert [s.id for s in assign_positions(drafts)] == ["b-2", "b-10"]
```

Add to `tests/domain/test_naming.py`, importing `AudioFormat` from `sermon_crawler.domain.audio`:

```python
def test_a_sermon_without_a_series_omits_the_series_field() -> None:
    assert name_of(series=None, position=None, series_size=None) == (
        "2025-09-28 - Example Pastor E - John 3.16-21 - Example Sermon Thirty Six.mp3"
    )


@pytest.mark.parametrize("fmt", list(AudioFormat))
def test_the_extension_follows_the_format(fmt: AudioFormat) -> None:
    result = build_filename(make_sermon(), fmt, directory_length=DIR)
    assert result.name == (
        "2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21 - Example Sermon Thirty Six"
        + fmt.extension
    )


@given(
    speaker=st.none() | _text,
    passages=st.lists(st.text(alphabet=_bmp, max_size=30), max_size=1),
    title=_text,
    fmt=st.sampled_from(AudioFormat),
)
def test_without_a_series_fields_split_back_exactly_and_the_extension_matches(
    speaker: str | None, passages: list[str], title: str, fmt: AudioFormat
) -> None:
    sermon = make_sermon(
        series=None,
        position=None,
        series_size=None,
        speaker=None if speaker is None else Speaker(id="1", name=speaker, slug="x"),
        passages=tuple(passages),
        title=title,
    )
    result = build_filename(sermon, fmt, directory_length=DIR)
    assert result.title_truncated is False
    assert result.name.endswith(fmt.extension)
    expected = [
        sermon.date.isoformat(),
        sanitize_field(speaker or ""),
        sanitize_field(passages_field(sermon.passages)),
        sanitize_field(title),
    ]
    stem = result.name.removesuffix(fmt.extension)
    assert stem.split(DELIMITER) == [field for field in expected if field]
```

Place the hypothesis test after the module's `_bmp` and `_text` strategies, which it uses.

Add to `tests/domain/test_filters.py`, importing `UnmatchedTerms`, `series_names`, and `unmatched_terms` from `sermon_crawler.domain.filters` where they are not already imported:

```python
LOOSE = make_sermon(id="99", series=None, position=None, series_size=None)


def test_a_series_filter_never_matches_a_sermon_without_a_series() -> None:
    assert not SermonFilter(series=("example",)).matches(LOOSE)


def test_a_sermon_without_a_series_passes_when_no_series_is_asked_for() -> None:
    assert SermonFilter().matches(LOOSE)


def test_sermons_without_a_series_add_no_series_name() -> None:
    catalog = [LOOSE, make_sermon()]
    assert series_names(catalog) == ["Example Series One"]
    assert unmatched_terms(SermonFilter(series=("example",)), catalog) == UnmatchedTerms((), ())
```

Add to `tests/domain/test_bible.py`, importing `Passage` and `clean_passage_text` from `sermon_crawler.domain.bible` where they are not already imported. Decision 6: these tests pin behavior that already exists.

```python
@pytest.mark.parametrize("dash", ["–", "—"])
def test_en_and_em_dashes_read_as_hyphens_and_raw_keeps_the_original(dash: str) -> None:
    raw = f"Habakkuk 1:12{dash}2:1"
    assert parse_passage(raw) == Passage(raw=raw, book=Book.HABAKKUK, reference="1:12-2:1")


@given(
    st.lists(
        st.sampled_from(["Hab ", "1", ":", "12", " ", "–", "—", "-"]), max_size=12
    ).map("".join)
)
def test_cleaning_text_with_en_and_em_dashes_is_idempotent(text: str) -> None:
    once = clean_passage_text(text)
    assert clean_passage_text(once) == once
    assert "–" not in once
    assert "—" not in once
```

- [x] **Step 3: Write the failing adapter-side tests**

In `tests/storage/test_catalog_cache.py`, add a third sermon to `SERMONS`: `make_sermon(id="3", slug="c", series=None, position=None, series_size=None, published=None)`. Change `GOOD_HEAD`'s `"schema_version": 1` to `"schema_version": 2`, and change the inline `"schema_version": 1` in the two `test_unreadable_cache_raises_cache_invalid` cases for "a different church" and "`built_at` without a timezone" to `2` as well. Left at `1`, they would fail the version check first and still pass `pytest.raises(CacheInvalid)`, so they would stop testing the church and timezone checks. Add the following, importing `json`:

```python
def test_a_schema_1_cache_from_m2_is_invalid_so_the_catalog_rebuilds(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    save_catalog(path, CHURCH, SERMONS, built_at=START, complete=True)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["schema_version"] = 1
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(CacheInvalid, match="schema version 1, expected 2"):
        load_catalog(path, CHURCH)


def test_a_cached_position_without_a_series_is_invalid(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    save_catalog(path, CHURCH, SERMONS, built_at=START, complete=True)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["sermons"][0]["series"] = None
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(CacheInvalid):
        load_catalog(path, CHURCH)
```

Add to `tests/storage/test_index_file.py`:

```python
def test_build_row_for_a_sermon_without_a_series() -> None:
    sermon = make_sermon(series=None, position=None, series_size=None)
    built = build_row(
        sermon, filename="x.mp3", audio_url=None, audio_status="no_audio", indexed_at=START
    )
    assert (built.series, built.position, built.series_size) == ("", "", "")


def test_a_row_without_a_position_sorts_after_numbered_rows_that_day() -> None:
    rows = [row(sermon_id="1", position=""), row(sermon_id="2", position="3")]
    assert [r.sermon_id for r in merge_rows({}, rows)] == ["2", "1"]
```

Add to `tests/storage/test_tagger.py`, importing `ID3` from `mutagen.id3`, `MP3_BYTES` from `tests.fakes`, and `make_sermon` from `tests.factories` where they are not already imported:

```python
def test_a_sermon_without_a_series_has_no_album_or_track(tmp_path: Path) -> None:
    path = tmp_path / "a.mp3"
    path.write_bytes(MP3_BYTES)
    write_tags(path, make_sermon())
    write_tags(path, make_sermon(series=None, position=None, series_size=None))
    tags = ID3(path)
    assert "TALB" not in tags  # the earlier album was removed, not left stale
    assert "TRCK" not in tags
    assert str(tags["TIT2"]) == "Example Sermon Thirty Six"
```

Add to `tests/app/test_run_archive.py`, importing `Kind` and `plan_jobs` from `sermon_crawler.app.archiving`, `Resolution` from `sermon_crawler.app.context`, and `audio_url_for` from `tests.fakes` where they are not already imported:

```python
def test_a_sermon_without_a_series_plans_no_series_page() -> None:
    sermon = make_sermon(series=None, position=None, series_size=None)
    jobs = plan_jobs([sermon], {sermon.key: Resolution("ok", audio_url_for(sermon.id))})
    assert [job.kind for job in jobs] == [Kind.PAGE, Kind.AUDIO]
```

- [x] **Step 4: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/domain tests/storage tests/app/test_run_archive.py -q`
Expected: FAIL. `sermon_crawler.domain.audio` does not exist, `placed` validates nothing, `build_filename` takes no format, and so on. The two dash tests in `test_bible.py` already PASS (Decision 6).

- [x] **Step 5: Add `AudioFormat`**

Create `src/sermon_crawler/domain/audio.py`:

```python
"""Audio formats a recording can arrive in (extension spec section 3.3)."""

from enum import Enum


class AudioFormat(Enum):
    """A recording's container; the value is what ``state.db`` stores."""

    MP3 = "mp3"
    WAV = "wav"
    M4A = "m4a"

    @property
    def extension(self) -> str:
        """The library file's extension, e.g. ``.mp3``."""
        return f".{self.value}"
```

- [x] **Step 6: Make series, publish time, and position optional**

In `src/sermon_crawler/domain/sermon.py`, change `SermonDraft.published` to `dt.datetime | None` and `SermonDraft.series` to `Series | None`. Change `placed` to `def placed(self, position: int | None, series_size: int | None) -> Sermon:` and leave its body unchanged. Replace the `Sermon` class:

```python
@dataclass(frozen=True)
class Sermon(SermonDraft):
    """A sermon with its 1-based position in its series (spec section 3.1).

    A sermon with no series has no position and no series size; one with a series has both.
    """

    position: int | None
    series_size: int | None

    def __post_init__(self) -> None:
        has_series = self.series is not None
        if (self.position is not None, self.series_size is not None) != (has_series, has_series):
            msg = f"sermon {self.id}: a series needs a position and size; only a series has them"
            raise ValueError(msg)

    @property
    def key(self) -> SermonKey:
        """The sermon's identity across churches."""
        return SermonKey(self.church.slug, self.id)
```

In `src/sermon_crawler/domain/positions.py`, replace `sermon_sort_key` and `assign_positions`:

```python
def sermon_sort_key(sermon: Sermon) -> tuple[dt.date, bool, int, NaturalKey, str]:
    """Order sermons by date, then position (none last), then id."""
    position = sermon.position
    return (sermon.date, position is None, position or 0, natural_key(sermon.id), sermon.id)


def _series_order(draft: SermonDraft) -> tuple[dt.date, bool, dt.datetime, NaturalKey, str]:
    """Date, then publish time (none last), then id.

    ``datetime.min`` stands in for a missing time. It is only ever compared with another
    missing one, because the flag before it already differs from every known time.
    """
    published = draft.published
    return (
        draft.date,
        published is None,
        published or dt.datetime.min,
        natural_key(draft.id),
        draft.id,
    )


def assign_positions(drafts: Iterable[SermonDraft]) -> list[Sermon]:
    """Number each series' sermons from 1 by (sermon date, publish time, id).

    A sermon with no series gets no number. Positions are computed over whatever drafts are
    passed in, which callers must make the whole catalog, never a filtered subset, so a
    number never depends on filters.
    """
    by_series: dict[str, list[SermonDraft]] = defaultdict(list)
    placed: list[Sermon] = []
    for draft in drafts:
        if draft.series is None:
            placed.append(draft.placed(None, None))
        else:
            by_series[draft.series.id].append(draft)
    for group in by_series.values():
        ordered = sorted(group, key=_series_order)
        placed.extend(d.placed(i, len(ordered)) for i, d in enumerate(ordered, start=1))
    return sorted(placed, key=sermon_sort_key)
```

- [x] **Step 7: Take the extension from the format, and drop the series field when there is none**

In `src/sermon_crawler/domain/naming.py`, delete `EXTENSION = ".mp3"`, add `from sermon_crawler.domain.audio import AudioFormat`, and replace `build_filename`:

```python
def build_filename(
    sermon: Sermon, fmt: AudioFormat, *, directory_length: int, max_path: int = MAX_PATH_CHARS
) -> Filename:
    """Name ``sermon``'s ``fmt`` file, omitting empty fields and truncating only the title."""
    series = sermon.series
    head = [
        field
        for field in (
            sermon.date.isoformat(),
            "" if series is None else sanitize_field(f"{series.name} {sermon.position:02d}"),
            sanitize_field(sermon.speaker.name if sermon.speaker else ""),
            sanitize_field(passages_field(sermon.passages)),
        )
        if field
    ]
    title = sanitize_field(sermon.title)
    extension = fmt.extension
    budget = max_path - directory_length - 1 - len(extension) - len(PART_SUFFIX)  # UTF-16 units
    full = DELIMITER.join([*head, title] if title else head)
    if utf16_length(full) <= budget:
        return Filename(full + extension, title_truncated=False)
    fixed = DELIMITER.join(head)
    if utf16_length(fixed) > budget:
        msg = (
            f"{directory_length + 1 + utf16_length(fixed) + len(extension) + len(PART_SUFFIX)} "
            f"characters without the title exceeds the {max_path}-character path limit"
        )
        raise FilenameTooLong(msg)
    short = _shorten(title, budget - utf16_length(fixed) - len(DELIMITER))
    name = DELIMITER.join([*head, short]) if short else fixed
    return Filename(name + extension, title_truncated=True)
```

The `Sermon` invariant guarantees a position whenever there is a series.

In `src/sermon_crawler/app/context.py`, import `AudioFormat` and change `filename_for`:

```python
    def filename_for(self, sermon: Sermon, fmt: AudioFormat) -> Filename:
        """The sermon's library filename for a ``fmt`` file; raises FilenameTooLong (E20)."""
        return build_filename(
            sermon,
            fmt,
            directory_length=utf16_length(str(self.paths.church_dir.absolute())),
            max_path=self.deps.max_path,
        )
```

Update its three callers, importing `AudioFormat` in each module:

- `src/sermon_crawler/app/downloads.py` `_plan`: `filename = ctx.filename_for(sermon, AudioFormat.MP3)`, with the comment `# every download is an mp3 until M4 detects the format from the bytes`.
- `src/sermon_crawler/app/run.py` `_dry_run_line`: `return ctx.filename_for(sermon, AudioFormat.MP3).name`, with the comment `# the format is known only once bytes arrive`.
- `src/sermon_crawler/app/indexing.py` `_filename`: `filename = ctx.filename_for(sermon, AudioFormat.MP3)`. Task 3 replaces this with the downloaded file's format.

- [x] **Step 8: Handle a missing series in filters, archiving, tags, the index, and the cache**

In `src/sermon_crawler/domain/filters.py`, replace the series check in `SermonFilter.matches`:

```python
        if self.series:
            series = sermon.series
            if series is None or not any(
                _contains(term, series.name, series.slug) for term in self.series
            ):
                return False
```

In `unmatched_terms`, build `series = {(s.series.name, s.series.slug) for s in catalog if s.series is not None}`. In `series_names`, return `sorted({s.series.name for s in sermons if s.series is not None}, key=str.casefold)`.

In `src/sermon_crawler/app/archiving.py` `plan_jobs`, guard the series job:

```python
    for sermon in sermons:
        if sermon.series is not None:  # a sermon with no series has no series page
            add(ArchiveJob(Kind.SERIES, sermon.series.url, None, sermon.series))
```

In `src/sermon_crawler/storage/tagger.py` `_write`, replace the `TALB` and `TRCK` lines:

```python
    if sermon.series is not None:
        tags.add(TALB(encoding=_UTF16, text=sermon.series.name))
    if sermon.position is not None and sermon.series_size is not None:
        tags.add(TRCK(encoding=_UTF16, text=f"{sermon.position}/{sermon.series_size}"))
```

In `src/sermon_crawler/storage/index_file.py` `build_row`, write:

```python
        series=sermon.series.name if sermon.series is not None else "",
        position="" if sermon.position is None else str(sermon.position),
        series_size="" if sermon.series_size is None else str(sermon.series_size),
```

and sort a row with no position after the numbered rows of its day:

```python
    return sorted(
        merged.values(),
        key=lambda r: (
            r.date,
            r.position == "",
            _number(r.position),
            natural_key(r.sermon_id),
            r.sermon_id,
        ),
    )
```

In `src/sermon_crawler/storage/catalog_cache.py`, set `SCHEMA_VERSION = 2  # 2 (M3): text ids; series, publish time and position may be null`. In `_encode`, add `series = sermon.series` beside `speaker`, and write `"published": None if sermon.published is None else sermon.published.isoformat()` and `"series": None if series is None else {...}` (the same four keys as before, read from `series`). The position and size are written as they are, `None` included. Replace `_decode`:

```python
def _optional_int(value: Any) -> int | None:
    return None if value is None else int(value)


def _decode(item: dict[str, Any], church: Church) -> Sermon:
    series = item["series"]
    speaker = item["speaker"]
    published = item["published"]
    return Sermon(
        church=church,
        id=str(item["id"]),
        slug=str(item["slug"]),
        title=str(item["title"]),
        date=dt.date.fromisoformat(item["date"]),
        published=None if published is None else dt.datetime.fromisoformat(published),
        series=None
        if series is None
        else Series(
            id=str(series["id"]),
            name=str(series["name"]),
            slug=str(series["slug"]),
            url=str(series["url"]),
        ),
        speaker=None
        if speaker is None
        else Speaker(id=str(speaker["id"]), name=str(speaker["name"]), slug=str(speaker["slug"])),
        passages=tuple(parse_passage(str(raw)) for raw in item["passages"]),
        page_url=str(item["page_url"]),
        position=_optional_int(item["position"]),
        series_size=_optional_int(item["series_size"]),
    )
```

A position that contradicts its series raises `ValueError` from `Sermon.__post_init__`, and `load_catalog` already turns that into `CacheInvalid`.

In `tests/fakes.py` `FakeSource.series_listing`, compare with `s.series is not None and s.series.url == series.url`.

- [x] **Step 9: Fix every remaining call site**

Run `uv run mypy` and fix each error:

- Every `build_filename(sermon, directory_length=...)` in tests becomes `build_filename(sermon, AudioFormat.MP3, directory_length=...)`, `name_of` included.
- The `EXTENSION` imports in `tests/app/test_run_downloads.py` and `tests/app/test_run_index.py` become `AudioFormat`, and `len(EXTENSION)` becomes `len(AudioFormat.MP3.extension)`.
- For `sermon.series.name` and similar on a `Series | None` in tests (the factories' default series is set), add `assert sermon.series is not None` before the use.
- In `_position` in `tests/domain/test_positions.py`, add `assert sermon.position is not None` before `return sermon.position`.

Then run `uv run pytest --no-testmon -n auto -q -m "not live"` and fix what remains.

- [x] **Step 10: Run the gate**

Run the gate command.
Expected: PASS.

- [x] **Step 11: Commit**

```bash
git add src tests
git commit -m "feat: allow sermons without a series and name files by audio format"
```

> **As built (`f30a9c7`):** diverged — the two test_bible.py dash tests use –/— escapes instead of literal dashes; reason: ruff RUF001 rejects the literal en dash.

---

### Task 3: `state.db` schema version, migration, and `format` column; the index `format` column

Ext §3.5. `state.db` gets `PRAGMA user_version`. A version-0 (M1/M2) database migrates in one transaction: `downloads.sermon_id` becomes `TEXT`, and a `format` column is added with every existing row an mp3. A newer version is E54. The index gains a `format` column (Decision 8).

**Files:**

- Modify: `src/sermon_crawler/storage/ledger.py`, `src/sermon_crawler/storage/index_file.py`
- Modify: `src/sermon_crawler/app/downloads.py`, `src/sermon_crawler/app/indexing.py`, `src/sermon_crawler/app/run.py`
- Create: `tests/app/test_run_state.py`
- Test: `tests/storage/test_ledger.py`, `tests/storage/test_index_file.py`, `tests/app/test_run_index.py`
- Modify: `tests/app/test_run_downloads.py` (its three `record_download` calls gain `audio_format=AudioFormat.MP3`; the file already imports `AudioFormat` from Task 2 Step 9)

**Interfaces:**

- Consumes: `AudioFormat` (Task 2), and `SermonKey` with string ids (Task 1).
- Produces: `SCHEMA_VERSION = 1` and `LedgerTooNew(Exception)` with `.version: int`, both in `sermon_crawler.storage.ledger`. `Ledger(path)` raises `LedgerTooNew` for a newer database.
- Produces: `DownloadRecord(key, filename, audio_url, downloaded_at, audio_format: AudioFormat)`.
- Produces: `Ledger.record_download(key, *, filename: str, audio_url: str, downloaded_at: dt.datetime, audio_format: AudioFormat) -> None`.
- Produces: `IndexRow.format: str`, the column after `filename`; `build_row(sermon, *, filename: str, audio_format: AudioFormat | None, audio_url: str | None, audio_status: str, indexed_at: dt.datetime) -> IndexRow`.

- [x] **Step 1: Write the failing ledger tests**

In `tests/storage/test_ledger.py`, add the imports `import sermon_crawler.storage.ledger as ledger_module`, `from sermon_crawler.domain.audio import AudioFormat`, and `LedgerTooNew` and `SCHEMA_VERSION` from `sermon_crawler.storage.ledger`. Add `audio_format=AudioFormat.MP3` to every existing `record_download(...)` call, and `AudioFormat.MP3` as the last argument of every `DownloadRecord(...)` the file builds. Then add:

```python
M2_ARCHIVE_SCHEMA = """
CREATE TABLE archived_urls (
    url TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('archived', 'submitted', 'failed')),
    snapshot_timestamp TEXT,
    checked_at TEXT NOT NULL
);
"""


def _user_version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as db:
        return int(db.execute("PRAGMA user_version").fetchone()[0])


def _column_types(path: Path) -> dict[str, str]:
    with closing(sqlite3.connect(path)) as db:
        return {row[1]: row[2] for row in db.execute("PRAGMA table_info(downloads)")}


def _version_0_ledger(path: Path) -> None:
    """The M2 layout: integer ids, no format column, and the archive table."""
    with closing(sqlite3.connect(path)) as db:
        db.executescript(M1_SCHEMA + M2_ARCHIVE_SCHEMA)
        db.execute(
            "INSERT INTO downloads VALUES (?, ?, ?, ?, ?)",
            (KEY.church, int(KEY.sermon_id), "a.mp3", "https://x/a.mp3", START.isoformat()),
        )
        db.execute(
            "INSERT INTO archived_urls VALUES (?, ?, ?, ?)",
            (PAGE, "archived", "20261002080000", START.isoformat()),
        )
        db.commit()


def test_a_new_ledger_starts_at_the_current_schema_version(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    with Ledger(path):
        pass
    assert _user_version(path) == SCHEMA_VERSION == 1
    assert _column_types(path)["sermon_id"] == "TEXT"
    assert _column_types(path)["format"] == "TEXT"


def test_a_version_0_ledger_migrates_with_text_ids_and_every_download_an_mp3(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state.db"
    _version_0_ledger(path)
    with Ledger(path) as ledger:
        record = ledger.download_record(KEY)
        archived = ledger.archive_record(PAGE)
    assert record == DownloadRecord(KEY, "a.mp3", "https://x/a.mp3", START, AudioFormat.MP3)
    assert archived is not None
    assert archived.status == "archived"
    assert _user_version(path) == 1
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("SELECT sermon_id, typeof(sermon_id), format FROM downloads").fetchall()
    assert rows == [("10002", "text", "mp3")]


def test_reopening_a_migrated_ledger_keeps_its_rows_and_version(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _version_0_ledger(path)
    with Ledger(path):
        pass
    with Ledger(path) as ledger:
        record = ledger.download_record(KEY)
    assert record == DownloadRecord(KEY, "a.mp3", "https://x/a.mp3", START, AudioFormat.MP3)
    assert _user_version(path) == 1


def test_a_failed_migration_leaves_the_version_0_ledger_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.db"
    _version_0_ledger(path)
    monkeypatch.setattr(
        ledger_module, "_MIGRATE_0_TO_1", (*ledger_module._MIGRATE_0_TO_1, "NOT SQL")
    )
    with pytest.raises(sqlite3.OperationalError):
        Ledger(path)
    assert _user_version(path) == 0
    assert _column_types(path)["sermon_id"] == "INTEGER"
    assert "format" not in _column_types(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT sermon_id FROM downloads").fetchall() == [(10002,)]
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
    assert "downloads_v1" not in tables
    path.rename(tmp_path / "moved.db")  # fails on Windows if the connection leaked


def test_e54_a_ledger_from_a_newer_version_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 2")
    with pytest.raises(LedgerTooNew) as caught:
        Ledger(path)
    assert caught.value.version == 2
    path.rename(tmp_path / "moved.db")  # fails on Windows if the connection leaked


def test_records_and_reads_back_the_audio_format(tmp_path: Path) -> None:
    with Ledger(tmp_path / "state.db") as ledger:
        ledger.record_download(
            KEY,
            filename="a.wav",
            audio_url="https://x/a.wav",
            downloaded_at=START,
            audio_format=AudioFormat.WAV,
        )
        record = ledger.download_record(KEY)
    assert record is not None
    assert record.audio_format is AudioFormat.WAV


def test_the_database_rejects_an_unknown_format(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    with Ledger(path):
        pass
    with (
        closing(sqlite3.connect(path)) as db,
        pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"),
    ):
        db.execute(
            "INSERT INTO downloads VALUES (?, ?, ?, ?, ?, ?)",
            ("c", "1", "a.flac", "https://x/a.flac", START.isoformat(), "flac"),
        )
```

- [x] **Step 2: Write the failing run-level tests**

Create `tests/app/test_run_state.py`:

```python
"""``state.db`` at run level: the M2 migration and E54 (extension spec section 3.5)."""

import sqlite3
from contextlib import closing

from sermon_crawler.app.context import ExitCode
from sermon_crawler.domain.audio import AudioFormat
from sermon_crawler.domain.naming import build_filename, utf16_length
from tests.app.conftest import Harness
from tests.factories import make_sermon
from tests.fakes import MP3_BYTES, START, FakeSource, audio_url_for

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


async def test_e54_a_ledger_from_a_newer_version_exits_2_before_any_network_call(
    harness: Harness,
) -> None:
    harness.state.mkdir(parents=True)
    with closing(sqlite3.connect(harness.state / "state.db")) as db:
        db.execute("PRAGMA user_version = 2")
    source = FakeSource([make_sermon()])
    outcome = await harness.run(source)
    assert outcome.code is ExitCode.USAGE
    assert "newer sermon-crawler" in outcome.output
    assert "Upgrade sermon-crawler" in outcome.output
    assert source.catalog_builds == 0
    assert source.resolved == []


async def test_a_library_from_m2_migrates_and_keeps_its_downloads(harness: Harness) -> None:
    sermon = make_sermon()
    folder = utf16_length(str(harness.church_dir.absolute()))
    name = build_filename(sermon, AudioFormat.MP3, directory_length=folder).name
    harness.church_dir.mkdir(parents=True)
    (harness.church_dir / name).write_bytes(MP3_BYTES)
    harness.state.mkdir(parents=True)
    with closing(sqlite3.connect(harness.state / "state.db")) as db:
        db.executescript(M1_SCHEMA)
        db.execute(
            "INSERT INTO downloads VALUES (?, ?, ?, ?, ?)",
            (sermon.church.slug, int(sermon.id), name, audio_url_for(sermon.id), START.isoformat()),
        )
        db.commit()
    outcome = await harness.run(FakeSource([sermon]))
    assert outcome.code is ExitCode.OK, outcome.output
    assert outcome.counts()["skipped"] == 1
    assert outcome.counts()["downloaded"] == 0
    with closing(sqlite3.connect(harness.state / "state.db")) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        rows = db.execute("SELECT sermon_id, typeof(sermon_id), format FROM downloads").fetchall()
    assert rows == [(sermon.id, "text", "mp3")]


async def test_a_dry_run_on_a_library_without_a_ledger_creates_none(harness: Harness) -> None:
    outcome = await harness.run(FakeSource([make_sermon()]), dry_run=True)
    assert outcome.code is ExitCode.OK, outcome.output
    assert not (harness.state / "state.db").exists()
```

- [x] **Step 3: Write the failing index tests**

In `tests/storage/test_index_file.py`, change `test_columns_match_the_spec` so `"format"` comes right after `"filename"`. Add `audio_format=None` to every existing `build_row(...)` call except the one in `test_build_row`. That one passes `audio_format=AudioFormat.MP3` and also asserts that the row's `format == "mp3"` (import `AudioFormat`). Then add:

```python
def test_a_sermon_not_yet_downloaded_has_no_format() -> None:
    built = build_row(
        make_sermon(),
        filename="x.mp3",
        audio_format=None,
        audio_url=None,
        audio_status="no_audio",
        indexed_at=START,
    )
    assert built.format == ""


def test_an_index_written_before_the_format_column_still_reads(tmp_path: Path) -> None:
    legacy = [column for column in COLUMNS if column != "format"]
    values = dict.fromkeys(legacy, "") | {"sermon_id": "1", "date": "2025-09-28"}
    path = tmp_path / "index.csv"
    path.write_text(
        ",".join(legacy) + "\n" + ",".join(values[c] for c in legacy) + "\n",
        encoding="utf-8-sig",
    )
    rows = read_index(path)
    assert rows["1"].format == ""
    assert rows["1"].date == "2025-09-28"
```

Add to `tests/app/test_run_index.py`, importing `datetime as dt`, `SermonFilter` from `sermon_crawler.domain.filters`, `make_sermon` from `tests.factories`, and `FakeSource` from `tests.fakes` where they are not already imported:

```python
async def test_the_format_column_shows_only_downloaded_files(harness: Harness) -> None:
    downloaded = make_sermon()
    pending = make_sermon(id="2", slug="born", title="Born", date=dt.date(2025, 9, 21), position=6)
    source = FakeSource([pending, downloaded])
    first = await harness.run(source, sermon_filter=SermonFilter(date_from=downloaded.date))
    assert first.counts()["downloaded"] == 1, first.output
    await harness.run(source, index=True)
    formats = {sermon_id: row.format for sermon_id, row in index_rows(harness).items()}
    assert formats == {downloaded.id: "mp3", pending.id: ""}
```

`index_rows` is the module's existing helper that reads `index.csv` into rows keyed by sermon id.

- [x] **Step 4: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/storage/test_ledger.py tests/storage/test_index_file.py tests/app/test_run_state.py tests/app/test_run_index.py -q`
Expected: FAIL. `LedgerTooNew` and `SCHEMA_VERSION` cannot be imported, `IndexRow` has no `format`, and so on.

- [x] **Step 5: Version and migrate the ledger**

In `src/sermon_crawler/storage/ledger.py`, add `from collections.abc import Sequence` and `from sermon_crawler.domain.audio import AudioFormat`. Replace `_SCHEMA` with:

```python
SCHEMA_VERSION = 1  # PRAGMA user_version; 0 is the M1/M2 layout (extension spec section 3.5)

_DOWNLOADS = """
CREATE TABLE {name} (
    church TEXT NOT NULL,
    sermon_id TEXT NOT NULL,
    filename TEXT NOT NULL COLLATE NOCASE,
    audio_url TEXT NOT NULL,
    downloaded_at TEXT NOT NULL,
    format TEXT NOT NULL DEFAULT 'mp3' CHECK (format IN ('mp3', 'wav', 'm4a')),
    PRIMARY KEY (church, sermon_id)
)
"""
_ARCHIVED_URLS = """
CREATE TABLE IF NOT EXISTS archived_urls (
    url TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('archived', 'submitted', 'failed')),
    snapshot_timestamp TEXT,
    checked_at TEXT NOT NULL
)
"""
#: Version 0 to 1: ids become text (1234 becomes '1234'); every existing download is an mp3.
_MIGRATE_0_TO_1: tuple[str, ...] = (
    _DOWNLOADS.format(name="downloads_v1"),
    "INSERT INTO downloads_v1 (church, sermon_id, filename, audio_url, downloaded_at) "
    "SELECT church, CAST(sermon_id AS TEXT), filename, audio_url, downloaded_at FROM downloads",
    "DROP TABLE downloads",
    "ALTER TABLE downloads_v1 RENAME TO downloads",
)


class LedgerTooNew(Exception):
    """``state.db`` was written by a newer sermon-crawler (extension spec E54)."""

    def __init__(self, version: int) -> None:
        super().__init__(
            f"state.db has schema version {version}; this version knows up to {SCHEMA_VERSION}"
        )
        self.version = version


def _prepare(db: sqlite3.Connection) -> None:
    """Bring ``db`` to SCHEMA_VERSION, or refuse it when it is newer (E54)."""
    version = int(db.execute("PRAGMA user_version").fetchone()[0])
    if version > SCHEMA_VERSION:
        raise LedgerTooNew(version)
    if version < SCHEMA_VERSION:
        has_downloads = (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'downloads'"
            ).fetchone()
            is not None
        )
        steps = _MIGRATE_0_TO_1 if has_downloads else (_DOWNLOADS.format(name="downloads"),)
        _in_one_transaction(db, (*steps, f"PRAGMA user_version = {SCHEMA_VERSION}"))
    db.execute(_ARCHIVED_URLS)


def _in_one_transaction(db: sqlite3.Connection, statements: Sequence[str]) -> None:
    """Run ``statements`` so that all of them take effect or none do.

    Python's sqlite3 opens no transaction before DDL, so the connection is switched to
    autocommit for the duration and the transaction is begun and ended by hand.
    """
    db.isolation_level = None
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            for statement in statements:
                db.execute(statement)
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")
    finally:
        db.isolation_level = ""  # back to the default that every other method relies on
```

In `Ledger.__init__`, replace `self._db.executescript(_SCHEMA)` with `_prepare(self._db)`. Keep the `try`/`except BaseException: close` around it, so a refused or failed database never leaks its connection.

Add the format to the record and its methods:

```python
@dataclass(frozen=True)
class DownloadRecord:
    """A sermon this library holds, the filename it holds it under, and its format."""

    key: SermonKey
    filename: str
    audio_url: str
    downloaded_at: dt.datetime
    audio_format: AudioFormat
```

```python
    def download_record(self, key: SermonKey) -> DownloadRecord | None:
        """Return the sermon's download record, if any."""
        row = self._db.execute(
            "SELECT filename, audio_url, downloaded_at, format FROM downloads "
            "WHERE church = ? AND sermon_id = ?",
            (key.church, key.sermon_id),
        ).fetchone()
        if row is None:
            return None
        return DownloadRecord(
            key, row[0], row[1], dt.datetime.fromisoformat(row[2]), AudioFormat(row[3])
        )
```

```python
    def record_download(
        self,
        key: SermonKey,
        *,
        filename: str,
        audio_url: str,
        downloaded_at: dt.datetime,
        audio_format: AudioFormat,
    ) -> None:
        """Insert or replace the sermon's download record."""
        with self._db:
            self._db.execute(
                "INSERT INTO downloads "
                "(church, sermon_id, filename, audio_url, downloaded_at, format) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (church, sermon_id) DO UPDATE SET filename = excluded.filename, "
                "audio_url = excluded.audio_url, downloaded_at = excluded.downloaded_at, "
                "format = excluded.format",
                (
                    key.church,
                    key.sermon_id,
                    filename,
                    audio_url,
                    downloaded_at.isoformat(),
                    audio_format.value,
                ),
            )
```

In `src/sermon_crawler/app/downloads.py` `_record`, pass `audio_format=AudioFormat.MP3`, with the comment `# M4 records the format detected from the bytes`.

- [x] **Step 6: Check the ledger at the start of a run (E54)**

In `src/sermon_crawler/app/run.py`, import `Ledger` and `LedgerTooNew` from `sermon_crawler.storage.ledger`. Make these the first lines of `_run_steps`:

```python
async def _run_steps(ctx: RunContext) -> ExitCode | None:
    if not _ledger_usable(ctx):
        return ExitCode.USAGE
    sermons = await load_catalog_for_run(ctx)
```

and add:

```python
def _ledger_usable(ctx: RunContext) -> bool:
    """Migrate an older ``state.db`` now, and refuse a newer one before any network call (E54).

    A library with no ``state.db`` yet is left alone, so a dry run still creates none.
    """
    if not ctx.paths.ledger.exists():
        return True
    try:
        with Ledger(ctx.paths.ledger):
            return True
    except LedgerTooNew as exc:
        ctx.say(
            f"{ctx.paths.ledger} was written by a newer sermon-crawler (schema version "
            f"{exc.version}). Upgrade sermon-crawler to use this library."
        )
        return False
```

- [x] **Step 7: Add the index `format` column**

In `src/sermon_crawler/storage/index_file.py`, import `AudioFormat` and add `format: str` to `IndexRow` right after `filename: str`. After `COLUMNS`, add:

```python
#: The columns before M3 added ``format``; such a file still reads (plan Decision 8).
_LEGACY_COLUMNS: tuple[str, ...] = tuple(column for column in COLUMNS if column != "format")
```

`build_row` gains the keyword `audio_format: AudioFormat | None` after `filename`, and writes `format="" if audio_format is None else audio_format.value`. Its docstring becomes `"""Describe ``sermon`` as an index row; ``audio_format`` is the downloaded file's."""`.

In `read_index`, accept either layout:

```python
            if tuple(reader.fieldnames or ()) not in (COLUMNS, _LEGACY_COLUMNS):
                msg = f"unexpected columns {reader.fieldnames}"
                raise IndexUnreadable(msg)
            rows: dict[str, IndexRow] = {}
            for record in reader:
                if None in record or None in record.values():
                    msg = f"line {reader.line_num} has the wrong number of fields"
                    raise IndexUnreadable(msg)
                parsed = IndexRow(**{"format": "", **record})
```

The rest of the loop is unchanged.

In `src/sermon_crawler/app/indexing.py`, import `AudioFormat` and `Ledger`. Build the rows from the ledger's formats:

```python
def index_step(
    ctx: RunContext, sermons: Sequence[Sermon], resolutions: Mapping[SermonKey, Resolution]
) -> None:
    """Merge every matched sermon into the index; never lose the run's rows (E22, E23)."""
    now = ctx.deps.clock.now()
    formats = _downloaded_formats(ctx, sermons)
    rows = [
        build_row(
            sermon,
            filename=_filename(ctx, sermon, formats.get(sermon.key, AudioFormat.MP3)),
            audio_format=formats.get(sermon.key),
            audio_url=resolutions[sermon.key].audio_url,
            audio_status=resolutions[sermon.key].status,
            indexed_at=now,
        )
        for sermon in sermons
    ]
```

The rest of `index_step` is unchanged. Add:

```python
def _downloaded_formats(
    ctx: RunContext, sermons: Sequence[Sermon]
) -> dict[SermonKey, AudioFormat]:
    """The format of each sermon already in the library; none before the first download."""
    if not ctx.paths.ledger.exists():
        return {}
    with Ledger(ctx.paths.ledger) as ledger:
        records = [ledger.download_record(sermon.key) for sermon in sermons]
    return {record.key: record.audio_format for record in records if record is not None}
```

Change `_filename(ctx: RunContext, sermon: Sermon, fmt: AudioFormat) -> str` to call `ctx.filename_for(sermon, fmt)`.

- [x] **Step 8: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/storage tests/app -q`
Expected: PASS. `uv run mypy` lists any call site still missing the new argument (`record_download` or `build_row` without `audio_format`, a four-argument `DownloadRecord(...)`). Add the argument to each. The known ones are the three `ledger.record_download(...)` calls in `tests/app/test_run_downloads.py` (`test_e18_a_file_owned_by_another_sermon_is_not_overwritten`, `test_e18_a_ledger_owned_name_is_not_downloaded_over_even_when_the_file_is_missing`, `test_e18_a_rename_onto_a_ledger_owned_name_is_refused`): add `audio_format=AudioFormat.MP3` to each.

- [x] **Step 9: Run the gate**

Run the gate command.
Expected: PASS.

- [x] **Step 10: Commit**

```bash
git add src tests
git commit -m "feat: version state.db, migrate M2 ledgers, and record each file's format"
```

> **As built (`10898ac`):** diverged — _in_one_transaction resets db.isolation_level to "DEFERRED" instead of ""; reason: "" fails strict mypy and the two are equivalent. Also added a non-numeric text-id round-trip test (ledger minor from Task 1 review).

---

### Task 4: The adapter contract, the Loud adapter package, and the registry

Ext §4.2 and §5. The adapter contract goes in `sources/protocol.py` (Decision 2). The Loud modules move into `sources/loud/` (Decision 5) and gain an Options model and a detector (ext §4.3, Loud only). `sources/registry.py` lists the adapters in detection order. `sources/churches.py` keeps working until Task 5 deletes it.

**Files:**

- Move: `src/sermon_crawler/sources/loud_api.py` → `src/sermon_crawler/sources/loud/api.py`
- Move: `src/sermon_crawler/sources/loud_html.py` → `src/sermon_crawler/sources/loud/pages.py`
- Move: `src/sermon_crawler/sources/loud_wordpress.py` → `src/sermon_crawler/sources/loud/source.py`
- Create: `src/sermon_crawler/sources/loud/__init__.py`, `loud/options.py`, `loud/detect.py`, `src/sermon_crawler/sources/registry.py`
- Modify: `src/sermon_crawler/sources/protocol.py`, `src/sermon_crawler/sources/churches.py`, `.importlinter`
- Modify: the imports in `tests/sources/test_loud_html.py`, `tests/sources/test_loud_wordpress.py`, `tests/test_live.py`, and any other file `grep` finds
- Create: `tests/sources/test_protocol.py`, `tests/sources/test_loud_detect.py`, `tests/sources/test_registry.py`

**Interfaces:**

- Consumes: `LoudWordPressSource(church, client, clock)`, `API_PREFIX`, and `request_with_retry`. Step 1 moves `sources/loud_wordpress.py` after Task 1 (Task 1 Step 5) has given it string ids, so Task 4 runs after Task 1.
- Produces, in `sermon_crawler.sources.protocol`:
  - `Homepage(url: str, html: str)`, frozen, with the property `origin -> str` (`"https://host[:port]"`).
  - `Detection(adapter: str, url: str, options: BaseModel)`, frozen.
  - `NotDetected(adapter: str, reason: str)`, frozen.
  - `Detector = Callable[[Homepage, httpx.AsyncClient, Clock], Awaitable[Detection | NotDetected]]`.
  - `SourceFactory = Callable[[Church, BaseModel, httpx.AsyncClient, Clock], SermonSource]`.
  - `Adapter(name: str, options_model: type[BaseModel], detect: Detector, make_source: SourceFactory)`, frozen.
- Produces: `sermon_crawler.sources.loud.ADAPTER: Adapter`; `sermon_crawler.sources.loud.options.NAME == "loud-wordpress"`; `LoudOptions` (no fields, `extra="forbid"`, frozen); `sermon_crawler.sources.loud.detect.detect`.
- Produces: `sermon_crawler.sources.registry.ADAPTERS: dict[str, Adapter]`, in detection order.

- [x] **Step 1: Move the Loud modules**

```bash
mkdir -p src/sermon_crawler/sources/loud
git mv src/sermon_crawler/sources/loud_api.py src/sermon_crawler/sources/loud/api.py
git mv src/sermon_crawler/sources/loud_html.py src/sermon_crawler/sources/loud/pages.py
git mv src/sermon_crawler/sources/loud_wordpress.py src/sermon_crawler/sources/loud/source.py
grep -rn "loud_api\|loud_html\|loud_wordpress" src tests scripts pyproject.toml .importlinter
```

Fix every hit `grep` prints:

- In `src/sermon_crawler/sources/loud/source.py`: `from sermon_crawler.sources.loud.api import SERMON_FIELDS, TERM_FIELDS, ApiSermon, ApiTerm` and `from sermon_crawler.sources.loud.pages import (...)`.
- In `src/sermon_crawler/sources/churches.py`: `from sermon_crawler.sources.loud.source import LoudWordPressSource`.
- In `tests/sources/test_loud_wordpress.py`: replace `from sermon_crawler.sources import loud_html, loud_wordpress` with `from sermon_crawler.sources.loud import pages as loud_html` and `from sermon_crawler.sources.loud import source as loud_wordpress`. The aliases keep every `monkeypatch.setattr(loud_html, ...)` and `monkeypatch.setattr(loud_wordpress, ...)` working. Also change `sermon_crawler.sources.loud_api` to `sermon_crawler.sources.loud.api` and `sermon_crawler.sources.loud_wordpress` to `sermon_crawler.sources.loud.source`.
- In `tests/sources/test_loud_html.py` and `tests/test_live.py`: `sermon_crawler.sources.loud_html` becomes `sermon_crawler.sources.loud.pages`.
- A dotted string such as `"sermon_crawler.sources.loud_wordpress.X"` in a `monkeypatch.setattr` gets the new module path.

Create `src/sermon_crawler/sources/loud/__init__.py` as an empty file for now. Step 6 fills it in.

Run: `uv run pytest --no-testmon -n auto -q -m "not live"`
Expected: PASS. The move changes no behavior.

- [x] **Step 2: Write the failing contract and detector tests**

Create `tests/sources/test_protocol.py`:

```python
import pytest

from sermon_crawler.sources.protocol import Homepage


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        ("https://grace.example.org/", "https://grace.example.org"),
        ("https://www.grace.example.org/welcome/?x=1#top", "https://www.grace.example.org"),
        ("http://grace.example.org:8080/home", "http://grace.example.org:8080"),
    ],
)
def test_the_origin_is_the_scheme_and_host_of_the_final_address(url: str, origin: str) -> None:
    assert Homepage(url=url, html="").origin == origin
```

Create `tests/sources/test_loud_detect.py`:

```python
from collections.abc import Callable

import httpx
import pytest

from sermon_crawler.config import RETRY_ATTEMPTS
from sermon_crawler.sources.loud.detect import detect
from sermon_crawler.sources.loud.options import LoudOptions
from sermon_crawler.sources.protocol import Detection, Homepage, NotDetected
from tests.fakes import FakeClock

HOME = Homepage(url="https://www.grace.example.org/welcome/", html="<html></html>")
PROBE = "https://www.grace.example.org/wp-json/wp/v2/loud_sermon"
CHECK = "GET /wp-json/wp/v2/loud_sermon?per_page=1"

Respond = Callable[[httpx.Request], httpx.Response]


async def run_detect(respond: Respond) -> tuple[Detection | NotDetected, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return respond(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await detect(HOME, client, FakeClock())
    return result, seen


async def test_a_loud_site_is_detected_at_its_origin() -> None:
    result, seen = await run_detect(lambda request: httpx.Response(200, json=[{"id": 1}]))
    assert result == Detection(
        adapter="loud-wordpress", url="https://www.grace.example.org", options=LoudOptions()
    )
    [request] = seen
    assert str(request.url.copy_with(query=None)) == PROBE
    assert request.url.params["per_page"] == "1"


async def test_an_empty_sermon_list_still_counts() -> None:
    result, _ = await run_detect(lambda request: httpx.Response(200, json=[]))
    assert isinstance(result, Detection)


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (404, None, "answered HTTP 404"),
        (200, {"code": "rest_no_route"}, "did not answer with a JSON list"),
        (200, "<html>not json</html>", "did not answer with JSON"),
    ],
)
async def test_a_site_without_the_loud_endpoint_is_not_detected(
    status: int, body: object, reason: str
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    result, _ = await run_detect(respond)
    assert result == NotDetected("loud-wordpress", f"{CHECK} {reason}")


async def test_an_unreachable_site_is_not_detected_after_the_usual_retries() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    result, seen = await run_detect(refuse)
    assert result == NotDetected("loud-wordpress", f"{CHECK} failed (ConnectError)")
    assert len(seen) == RETRY_ATTEMPTS
```

Create `tests/sources/test_registry.py`:

```python
import httpx
import pytest
from pydantic import ValidationError

from sermon_crawler.sources.loud.source import LoudWordPressSource
from sermon_crawler.sources.registry import ADAPTERS
from tests.factories import CHURCH
from tests.fakes import FakeClock


def test_detection_order_is_loud_first() -> None:
    assert list(ADAPTERS) == ["loud-wordpress"]


def test_each_adapter_is_registered_under_its_own_name() -> None:
    assert all(name == adapter.name for name, adapter in ADAPTERS.items())


@pytest.mark.parametrize("name", list(ADAPTERS))
def test_each_options_model_rejects_unknown_keys(name: str) -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        ADAPTERS[name].options_model.model_validate({"no_such_option": 1})


async def test_the_loud_adapter_makes_a_loud_source_for_the_church() -> None:
    adapter = ADAPTERS["loud-wordpress"]
    async with httpx.AsyncClient() as client:
        source = adapter.make_source(CHURCH, adapter.options_model(), client, FakeClock())
    assert isinstance(source, LoudWordPressSource)
    assert source.church is CHURCH
```

- [x] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/sources/test_protocol.py tests/sources/test_loud_detect.py tests/sources/test_registry.py -q`
Expected: FAIL with `ImportError`: `Homepage`, `sermon_crawler.sources.loud.detect`, and `sermon_crawler.sources.registry` do not exist yet.

- [x] **Step 4: Add the adapter contract**

In `src/sermon_crawler/sources/protocol.py`, add these imports:

```python
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from sermon_crawler.clock import Clock
```

Then append the following after `SermonSource`. The two aliases are evaluated at import time, so they must come after the `SermonSource` class they name.

```python
@dataclass(frozen=True)
class Homepage:
    """A church's homepage as fetched; ``url`` is the final address after redirects."""

    url: str
    html: str

    @property
    def origin(self) -> str:
        """Scheme and host of the final address, e.g. ``https://grace.example.org``."""
        parts = urlsplit(self.url)
        return f"{parts.scheme}://{parts.netloc}"


@dataclass(frozen=True)
class Detection:
    """A detector's proposal: the adapter to use, the church's base URL, and its options."""

    adapter: str
    url: str
    options: BaseModel


@dataclass(frozen=True)
class NotDetected:
    """Why a detector did not recognize a site; ``sermons add`` lists these (E40)."""

    adapter: str
    reason: str


Detector = Callable[[Homepage, httpx.AsyncClient, Clock], Awaitable[Detection | NotDetected]]
SourceFactory = Callable[[Church, BaseModel, httpx.AsyncClient, Clock], SermonSource]


@dataclass(frozen=True)
class Adapter:
    """One platform's code (extension spec section 4.2).

    ``name`` is the value of ``adapter`` in ``churches.toml``; ``options_model`` validates a
    church's ``[churches.<slug>.options]`` table and must forbid unknown keys.
    """

    name: str
    options_model: type[BaseModel]
    detect: Detector
    make_source: SourceFactory
```

Change the module docstring to `"""What a run needs from a church's website, and what an adapter provides (spec 4.1)."""`.

- [x] **Step 5: Add the Loud options and detector**

Create `src/sermon_crawler/sources/loud/options.py`:

```python
"""The Loud WordPress adapter's name and per-church options."""

from pydantic import BaseModel, ConfigDict

NAME = "loud-wordpress"


class LoudOptions(BaseModel):
    """Loud sites need no per-church settings, so any key under ``options`` is a mistake."""

    model_config = ConfigDict(extra="forbid", frozen=True)
```

Create `src/sermon_crawler/sources/loud/detect.py`:

```python
"""Recognizing a Loud WordPress site (extension spec section 4.3)."""

from __future__ import annotations

import httpx

from sermon_crawler.clock import Clock
from sermon_crawler.http import request_with_retry
from sermon_crawler.sources.loud.options import NAME, LoudOptions
from sermon_crawler.sources.loud.source import API_PREFIX
from sermon_crawler.sources.protocol import Detection, Homepage, NotDetected

PROBE = f"{API_PREFIX}/loud_sermon"
_CHECK = f"GET {PROBE}?per_page=1"


async def detect(
    homepage: Homepage, client: httpx.AsyncClient, clock: Clock
) -> Detection | NotDetected:
    """A Loud site answers the plugin's REST endpoint with a JSON list, even an empty one."""
    url = f"{homepage.origin}{PROBE}"
    try:
        response = await request_with_retry(
            client, "GET", url, clock=clock, params={"per_page": 1}
        )
    except httpx.HTTPStatusError as exc:
        return NotDetected(NAME, f"{_CHECK} answered HTTP {exc.response.status_code}")
    except httpx.HTTPError as exc:
        return NotDetected(NAME, f"{_CHECK} failed ({type(exc).__name__})")
    try:
        body = response.json()
    except ValueError:
        return NotDetected(NAME, f"{_CHECK} did not answer with JSON")
    if not isinstance(body, list):
        return NotDetected(NAME, f"{_CHECK} did not answer with a JSON list")
    return Detection(adapter=NAME, url=homepage.origin, options=LoudOptions())
```

- [x] **Step 6: Register the adapter**

Replace `src/sermon_crawler/sources/loud/__init__.py` with:

```python
"""The Loud WordPress adapter: WordPress sites running the Loud sermons plugin."""

from __future__ import annotations

import httpx
from pydantic import BaseModel

from sermon_crawler.clock import Clock
from sermon_crawler.domain.church import Church
from sermon_crawler.sources.loud.detect import detect
from sermon_crawler.sources.loud.options import NAME, LoudOptions
from sermon_crawler.sources.loud.source import LoudWordPressSource
from sermon_crawler.sources.protocol import Adapter, SermonSource


def make_source(
    church: Church, options: BaseModel, client: httpx.AsyncClient, clock: Clock
) -> SermonSource:
    """The Loud source for ``church``; Loud has no options to apply."""
    return LoudWordPressSource(church, client, clock)


ADAPTER = Adapter(name=NAME, options_model=LoudOptions, detect=detect, make_source=make_source)
```

Create `src/sermon_crawler/sources/registry.py`:

```python
"""The adapters this tool ships with (extension spec section 4.2).

Dict order is the detection order ``sermons add`` uses: Loud WordPress, then Rock RMS (M4),
then podcast RSS (M5), which is the fallback.
"""

from sermon_crawler.sources import loud
from sermon_crawler.sources.protocol import Adapter

ADAPTERS: dict[str, Adapter] = {adapter.name: adapter for adapter in (loud.ADAPTER,)}
```

- [x] **Step 7: Forbid adapters from importing each other**

Append to `.importlinter`:

```ini

[importlinter:contract:adapters-are-independent]
name = Adapters never import each other (extension spec section 5)
type = independence
modules =
    sermon_crawler.sources.loud
# M4 adds sermon_crawler.sources.rock here, and M5 sermon_crawler.sources.podcast.
```

Run: `uv run lint-imports`
Expected: `Contracts: 4 kept, 0 broken.`

- [x] **Step 8: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/sources -q`
Expected: PASS.

- [x] **Step 9: Run the gate**

Run the gate command.
Expected: PASS.

- [x] **Step 10: Commit**

```bash
git add .importlinter src tests
git commit -m "feat: add the adapter contract, a Loud adapter package, and the registry"
```

> **As built (`4d8ee2d`):** matches plan.

---

### Task 5: `churches.toml`, `--config`, and the CLI's church lookup (E36–E38)

Ext §4.1 and §4.4. Churches move out of the code. `sources/church_config.py` loads and validates the whole file before any network access, resolving each adapter and validating its options. The CLI gains `--config`, `sermons churches` lists the configured churches with their adapters, and `--church` resolves against the config. `sources/churches.py` is deleted.

**Files:**

- Create: `src/sermon_crawler/sources/church_config.py`, `churches.example.toml`, `tests/sources/test_church_config.py`
- Modify: `src/sermon_crawler/cli.py`, `.gitignore`, `tests/test_cli.py`, `tests/test_live.py`
- Delete: `src/sermon_crawler/sources/churches.py`, `tests/sources/test_churches.py`

**Interfaces:**

- Consumes: `Adapter`, `SermonSource` (Task 4); `ADAPTERS` (Task 4); `sanitize_field` (`domain.naming`); `Church`.
- Produces, in `sermon_crawler.sources.church_config`:
  - `CONFIG_FILENAME = "churches.toml"`.
  - `ConfigMissing(Exception)` (E36) and `ConfigInvalid(Exception)` (E37). Each message is ready to print.
  - `ConfiguredChurch(church: Church, adapter: Adapter, options: BaseModel)`, frozen, with `make_source(client: httpx.AsyncClient, clock: Clock) -> SermonSource`.
  - `is_valid_slug(slug: str) -> bool`, `name_problem(name: str) -> str | None`, and `base_url(text: str) -> str` (raises `ValueError`).
  - `parse_config(text: str, *, source: str, adapters: Mapping[str, Adapter] = ADAPTERS) -> dict[str, ConfiguredChurch]`.
  - `load_church_config(path: Path, adapters: Mapping[str, Adapter] = ADAPTERS) -> dict[str, ConfiguredChurch]`.
- Produces, in `sermon_crawler.cli`: the top-level `--config PATH` option (default `Path("churches.toml")`); `parse_fetch_options(parser, args, churches) -> tuple[FetchOptions, ConfiguredChurch]`; and `_fetch(options: FetchOptions, church: ConfiguredChurch) -> ExitCode`.

- [x] **Step 1: Write the failing config tests**

Create `tests/sources/test_church_config.py`:

```python
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from sermon_crawler.domain.church import Church
from sermon_crawler.sources.church_config import (
    ConfigInvalid,
    ConfigMissing,
    ConfiguredChurch,
    load_church_config,
    parse_config,
)
from sermon_crawler.sources.loud.options import LoudOptions
from sermon_crawler.sources.loud.source import LoudWordPressSource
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
    with pytest.raises(ConfigMissing, match="churches.example.toml") as caught:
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
            "churches.grace-fellowship.url: 'https://grace.example.org/?x=1' has a query or fragment",
        ),
        (
            GRACE + GRACE.replace("grace-fellowship]", "grace-two]"),
            "churches.grace-two.name: 'Grace Fellowship' is also churches.grace-fellowship's name",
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
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/sources/test_church_config.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'sermon_crawler.sources.church_config'`.

- [x] **Step 3: Write the loader**

Create `src/sermon_crawler/sources/church_config.py`:

```python
"""``churches.toml``: the user's churches, each naming its adapter (extension spec 4.1)."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sermon_crawler.clock import Clock
from sermon_crawler.domain.church import Church
from sermon_crawler.domain.naming import sanitize_field
from sermon_crawler.sources.protocol import Adapter, SermonSource
from sermon_crawler.sources.registry import ADAPTERS

CONFIG_FILENAME = "churches.toml"
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class ConfigMissing(Exception):
    """There is no church config file (extension spec E36)."""


class ConfigInvalid(Exception):
    """The church config cannot be used; the message names the file, church, and field (E37)."""


@dataclass(frozen=True)
class ConfiguredChurch:
    """A configured church with its adapter and validated options (plan Decision 1)."""

    church: Church
    adapter: Adapter
    options: BaseModel

    def make_source(self, client: httpx.AsyncClient, clock: Clock) -> SermonSource:
        """The adapter's source for this church."""
        return self.adapter.make_source(self.church, self.options, client, clock)


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    url: str
    adapter: str
    options: dict[str, Any] = Field(default_factory=dict)


def is_valid_slug(slug: str) -> bool:
    """Lowercase letters and digits with single hyphens between words: ``grace-fellowship``.

    The slug becomes a file name (``catalog/<slug>.json``) and a bare TOML key.
    """
    return _SLUG.fullmatch(slug) is not None


def name_problem(name: str) -> str | None:
    """Why ``name`` cannot name a church (it names the library folder), or None if it can."""
    clean = sanitize_field(name)
    if not clean:
        return f"{name!r} has no characters a folder name can use"
    if clean != name:
        return f"{name!r} cannot be a folder name as written; try {clean!r}"
    return None


def base_url(text: str) -> str:
    """The church site's address without a trailing slash; ValueError if it is not one."""
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        msg = f"{text!r} is not an http or https address"
        raise ValueError(msg)
    if parts.query or parts.fragment:
        msg = f"{text!r} has a query or fragment; give only the site's address"
        raise ValueError(msg)
    return text.rstrip("/")


def _first_error(exc: ValidationError) -> tuple[str, str]:
    error = exc.errors()[0]
    return ".".join(str(part) for part in error["loc"]), error["msg"]


def _church(
    slug: str, raw: object, where: str, adapters: Mapping[str, Adapter]
) -> ConfiguredChurch:
    if not is_valid_slug(slug):
        msg = (
            f"{where}: the slug must be lowercase letters and digits with single hyphens, "
            "e.g. grace-fellowship"
        )
        raise ConfigInvalid(msg)
    if not isinstance(raw, dict):
        msg = f"{where}: must be a table with name, url, and adapter"
        raise ConfigInvalid(msg)
    try:
        entry = _Entry.model_validate(raw)
    except ValidationError as exc:
        field, reason = _first_error(exc)
        msg = f"{where}.{field}: {reason}"
        raise ConfigInvalid(msg) from exc
    adapter = adapters.get(entry.adapter)
    if adapter is None:
        choices = ", ".join(adapters)
        msg = f"{where}.adapter: unknown adapter {entry.adapter!r}; choose from {choices}"
        raise ConfigInvalid(msg)
    try:
        options = adapter.options_model.model_validate(entry.options)
    except ValidationError as exc:
        field, reason = _first_error(exc)
        msg = f"{where}.options.{field}: {reason}"
        raise ConfigInvalid(msg) from exc
    problem = name_problem(entry.name)
    if problem is not None:
        msg = f"{where}.name: {problem}"
        raise ConfigInvalid(msg)
    try:
        url = base_url(entry.url)
    except ValueError as exc:
        msg = f"{where}.url: {exc}"
        raise ConfigInvalid(msg) from exc
    return ConfiguredChurch(Church(slug=slug, name=entry.name, base_url=url), adapter, options)


def parse_config(
    text: str, *, source: str, adapters: Mapping[str, Adapter] = ADAPTERS
) -> dict[str, ConfiguredChurch]:
    """Validate a whole church config; ConfigInvalid names the first problem (E37)."""
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        msg = f"{source}: not valid TOML: {exc}"
        raise ConfigInvalid(msg) from exc
    unknown = sorted(set(document) - {"churches"})
    if unknown:
        msg = (
            f"{source}: unknown top-level key {unknown[0]!r}; "
            "each church goes in a [churches.<slug>] table"
        )
        raise ConfigInvalid(msg)
    tables = document.get("churches", {})
    if not isinstance(tables, dict):
        msg = f"{source}: churches must be a table of [churches.<slug>] entries"
        raise ConfigInvalid(msg)
    churches: dict[str, ConfiguredChurch] = {}
    for slug, raw in tables.items():
        where = f"{source}: churches.{slug}"
        configured = _church(slug, raw, where, adapters)
        name = configured.church.name
        for other_slug, other in churches.items():
            if other.church.name.casefold() == name.casefold():
                msg = (
                    f"{where}.name: {name!r} is also churches.{other_slug}'s name; "
                    "each church needs its own library folder"
                )
                raise ConfigInvalid(msg)
        churches[slug] = configured
    return churches


def load_church_config(
    path: Path, adapters: Mapping[str, Adapter] = ADAPTERS
) -> dict[str, ConfiguredChurch]:
    """Read and validate ``path``: ConfigMissing (E36) if absent, ConfigInvalid (E37) if bad."""
    try:
        data = path.read_bytes()
    except FileNotFoundError as exc:
        msg = (
            f"{path} not found. Copy churches.example.toml to {path} and edit it, "
            "or run `sermons add <url>`."
        )
        raise ConfigMissing(msg) from exc
    except OSError as exc:
        msg = f"{path}: cannot be read ({exc})"
        raise ConfigInvalid(msg) from exc
    try:
        text = data.decode("utf-8-sig")  # Notepad may save with a BOM (plan Decision 12)
    except UnicodeDecodeError as exc:
        msg = f"{path}: not UTF-8 text ({exc})"
        raise ConfigInvalid(msg) from exc
    return parse_config(text, source=str(path), adapters=adapters)
```

- [x] **Step 4: Add the example config and ignore the real one**

Create `churches.example.toml`. Lines starting `##` are prose. Lines starting `# ` are examples, and the test above uncomments and validates them.

```toml
## The churches sermon-crawler downloads from. Copy this file to churches.toml (git ignores
## that file) and uncomment an example, or let `sermons add <url>` write the entry for you.
##
## Each [churches.<slug>] table is one church. The slug names it on the command line
## (`sermons fetch --church <slug>`) and keys its downloads and catalog cache, so keep a
## church's slug unchanged once you have downloaded from it: a new slug starts its library
## over. A slug is lowercase letters and digits with single hyphens between words.
##
##   name     shown in the tags, and the name of the church's folder in the library
##   url      the church website's address
##   adapter  the platform the website runs; each example below is one adapter

## A WordPress site with the Loud sermons plugin. This adapter has no options.
# [churches.grace-fellowship]
# name = "Grace Fellowship"
# url = "https://grace.example.org"
# adapter = "loud-wordpress"
```

Append to `.gitignore`:

```text
# The user's own churches and real-site captures (extension spec section 8.1).
churches.toml
local/
```

- [x] **Step 5: Run the config tests to verify they pass**

Run: `uv run pytest --no-testmon tests/sources/test_church_config.py -q`
Expected: PASS.

- [x] **Step 6: Write the failing CLI tests**

In `tests/test_cli.py`:

1. Add this module constant and helper, with the imports they need (`Callable` from `collections.abc`; `BaseModel` from `pydantic`; `ConfiguredChurch` from `sermon_crawler.sources.church_config`; `LoudOptions` from `sermon_crawler.sources.loud.options`; and `Adapter`, `Detection`, `Homepage`, `NotDetected` from `sermon_crawler.sources.protocol`):

   ```python
   CONFIG = (
       "[churches.grace-fellowship]\n"
       'name = "Grace Fellowship"\n'
       'url = "https://grace.example.org"\n'
       'adapter = "loud-wordpress"\n'
   )


   def configured(
       make_source: Callable[[Church, httpx.AsyncClient, Clock], SermonSource],
   ) -> ConfiguredChurch:
       """CHURCH on a stand-in adapter whose source is whatever ``make_source`` builds."""

       async def detect(
           homepage: Homepage, client: httpx.AsyncClient, clock: Clock
       ) -> Detection | NotDetected:
           return NotDetected("fake", "never used")

       def build(
           church: Church, options: BaseModel, client: httpx.AsyncClient, clock: Clock
       ) -> SermonSource:
           return make_source(church, client, clock)

       adapter = Adapter(name="fake", options_model=LoudOptions, detect=detect, make_source=build)
       return ConfiguredChurch(CHURCH, adapter, LoudOptions())
   ```

2. The autouse fixture `no_ia_keys` already does `monkeypatch.chdir(tmp_path)`. After that line, add `(tmp_path / "churches.toml").write_text(CONFIG, encoding="utf-8")`. Keep the fixture's name, and change its docstring to `"""Keys and churches.toml from the developer's environment must not reach these tests."""`.
3. Every fake that replaces `cli._fetch` (`fake_fetch` in `captured`, `interrupted`, `crashed`, `quits`, and the two crash-group fakes) gains a second parameter, `church: ConfiguredChurch`.
4. Each test that does `monkeypatch.setattr(cli, "make_source", fake_make_source)` drops that line and passes `configured(fake_make_source)` as the second argument of every `cli._fetch(...)` call it makes, e.g. `await cli._fetch(FetchOptions(church=CHURCH), configured(fake_make_source))`.
5. `test_churches_lists_grace_fellowship` becomes:

   ```python
   def test_churches_lists_each_church_with_its_adapter(capsys: pytest.CaptureFixture[str]) -> None:
       assert cli.main(["churches"]) == 0
       out = capsys.readouterr().out
       assert "grace-fellowship\tGrace Fellowship\thttps://grace.example.org\tloud-wordpress" in out
   ```

6. If `test_e1_bad_arguments_exit_2_before_any_network_call` has an unknown-church case, remove it: that case is now E38, tested below.

Then add:

```python
GRACE = (
    "[churches.grace-fellowship]\n"
    'name = "Grace Fellowship"\n'
    'url = "https://grace.example.org"\n'
    'adapter = "loud-wordpress"\n'
)


def test_config_comes_from_the_file_config_names(
    captured: list[FetchOptions], tmp_path: Path
) -> None:
    other = tmp_path / "other.toml"
    other.write_text(GRACE, encoding="utf-8")
    assert cli.main(["--config", str(other), "fetch", "--church", "grace-fellowship"]) == 0
    [options] = captured
    assert options.church.name == "Grace Fellowship"


def test_churches_with_none_configured_points_at_sermons_add(
    capsys: pytest.CaptureFixture[str],
) -> None:
    Path("churches.toml").write_text("", encoding="utf-8")
    assert cli.main(["churches"]) == 0
    assert "sermons add <url>" in capsys.readouterr().out


def test_e36_a_missing_church_config_exits_2_naming_both_remedies(
    captured: list[FetchOptions], capsys: pytest.CaptureFixture[str]
) -> None:
    Path("churches.toml").unlink()
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 2
    err = capsys.readouterr().err
    assert "churches.example.toml" in err
    assert "sermons add <url>" in err
    assert captured == []


def test_e37_an_invalid_church_config_exits_2_naming_the_field(
    captured: list[FetchOptions], capsys: pytest.CaptureFixture[str]
) -> None:
    Path("churches.toml").write_text(CONFIG + 'colour = "blue"\n', encoding="utf-8")
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 2
    assert "churches.grace-fellowship.colour" in capsys.readouterr().err
    assert captured == []


def test_e38_an_unknown_church_exits_2_listing_the_configured_ones(
    captured: list[FetchOptions], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["fetch", "--church", "nowhere"])
    assert caught.value.code == 2
    assert "configured: grace-fellowship" in capsys.readouterr().err
    assert captured == []


def test_e38_with_no_churches_configured_points_at_sermons_add(
    captured: list[FetchOptions], capsys: pytest.CaptureFixture[str]
) -> None:
    Path("churches.toml").write_text("", encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        cli.main(["fetch", "--church", "grace-fellowship"])
    assert caught.value.code == 2
    assert "sermons add <url>" in capsys.readouterr().err
```

In `tests/test_live.py` `_run_one_sermon`, write the live church's config before calling the CLI, and pass it:

```python
    config = tmp_path / "churches.toml"
    config.write_text(
        '[churches.grace-fellowship]\nname = "Grace Fellowship"\n'
        'url = "https://grace.example.org"\nadapter = "loud-wordpress"\n',
        encoding="utf-8",
    )
    argv = [
        "--config", str(config),
        "fetch", "--church", "grace-fellowship",
        "--from", day, "--to", day, "--series", series,
        "--out", str(tmp_path), "--no-archive",
    ]  # fmt: skip
```

- [x] **Step 7: Run the CLI tests to verify they fail**

Run: `uv run pytest --no-testmon tests/test_cli.py -q`
Expected: FAIL. `--config` is unknown, `sermons churches` prints no adapter, and `_fetch` takes one argument.

- [x] **Step 8: Wire the config into the CLI**

In `src/sermon_crawler/cli.py`, replace `from sermon_crawler.sources.churches import CHURCHES, make_source` with:

```python
from sermon_crawler.sources.church_config import (
    CONFIG_FILENAME,
    ConfigInvalid,
    ConfigMissing,
    ConfiguredChurch,
    load_church_config,
)
```

and add `from collections.abc import Mapping` beside the existing `Sequence` import.

In `build_parser`, add the top-level option before the subparsers, and update the `churches` help text:

```python
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(CONFIG_FILENAME),
        metavar="PATH",
        help=f"the church settings file (default: ./{CONFIG_FILENAME})",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("churches", help="list the churches in the settings file")
```

Change `parse_fetch_options` to take the loaded churches and return the configured church too. Its church lookup becomes E38:

```python
def parse_fetch_options(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    churches: Mapping[str, ConfiguredChurch],
) -> tuple[FetchOptions, ConfiguredChurch]:
    """Validate ``fetch`` arguments (spec E1, E38); ``parser.error`` exits with status 2."""
    configured = churches.get(args.church)
    if configured is None:
        if not churches:
            parser.error(f"no churches are configured in {args.config}; run `sermons add <url>`")
        parser.error(f"unknown church {args.church!r}; configured: {', '.join(sorted(churches))}")
```

The rest of the body is unchanged, except that it builds `FetchOptions(church=configured.church, ...)` and returns `(FetchOptions(...), configured)`.

Change `_fetch` to build the source from the configured church:

```python
async def _fetch(options: FetchOptions, church: ConfiguredChurch) -> ExitCode:
    """Build real dependencies and run one fetch; tests replace this seam.

    Exactly one source is built per run, by the church's adapter, and shared through ``Deps``
    by catalog building and audio-URL resolution, so the per-source request cap holds for the
    whole run. The Wayback Machine gets a client of its own: CDX lookups need a longer timeout,
    and the Internet Archive keys travel only in that client's requests, never to a church's
    site.
    """
```

In its body, `source=make_source(options.church, client, clock)` becomes `source=church.make_source(client, clock)`.

Replace the start of `main` up to `configure_logging()`:

```python
def main(argv: Sequence[str] | None = None) -> int:
    """Run ``sermons``; return the process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        churches = load_church_config(args.config)
    except (ConfigMissing, ConfigInvalid) as exc:  # E36, E37: before any network call
        print(f"error: {exc}", file=sys.stderr)
        return int(ExitCode.USAGE)
    if args.command == "churches":
        _list_churches(churches, args.config)
        return int(ExitCode.OK)
    options, church = parse_fetch_options(parser, args, churches)
    configure_logging()
    try:
        return int(asyncio.run(_fetch(options, church)))
```

The `except` clauses after it are unchanged. Add:

```python
def _list_churches(churches: Mapping[str, ConfiguredChurch], path: Path) -> None:
    if not churches:
        print(f"No churches are configured in {path}; run `sermons add <url>` to add one.")
    for slug, configured in churches.items():
        church = configured.church
        print(f"{slug}\t{church.name}\t{church.base_url}\t{configured.adapter.name}")
```

- [x] **Step 9: Delete the hardcoded church list**

```bash
git rm src/sermon_crawler/sources/churches.py tests/sources/test_churches.py
grep -rn "sources.churches\|CHURCHES" src tests scripts
```

Expected: no output.

- [x] **Step 10: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/test_cli.py tests/sources -q`
Expected: PASS.

- [x] **Step 11: Run the gate**

Run the gate command.
Expected: PASS.

- [x] **Step 12: Commit**

```bash
git add .gitignore churches.example.toml src tests
git commit -m "feat: read churches from churches.toml through the adapter registry"
```

> **As built (`6fd25b9`):** matches plan.

---

### Task 6: `sermons add <url>` (E39–E42)

Ext §4.3. Fetch the homepage, run each detector in registry order, propose a slug from the domain and a name from the page, and print the entry. Without `--dry-run`, refuse a slug that is already configured, append the entry as text so the user's comments survive, then reload the whole file and restore the original bytes if it no longer validates.

**Files:**

- Create: `src/sermon_crawler/sources/homepage.py`, `src/sermon_crawler/app/add.py`
- Modify: `src/sermon_crawler/sources/church_config.py`, `src/sermon_crawler/storage/atomic.py`, `src/sermon_crawler/cli.py`
- Create: `tests/sources/test_homepage.py`, `tests/app/test_add.py`
- Test: `tests/sources/test_church_config.py`, `tests/storage/test_atomic.py`, `tests/test_cli.py`

**Interfaces:**

- Consumes: `Homepage`, `Detection`, `NotDetected`, `Adapter` (Task 4); `ADAPTERS` (Task 4); and `load_church_config`, `ConfigInvalid`, `ConfigMissing`, `is_valid_slug`, `name_problem` (Task 5).
- Produces, in `sermon_crawler.sources.homepage`: `normalize_url(text: str) -> str` (raises `ValueError`), `async fetch_homepage(url: str, client: httpx.AsyncClient, clock: Clock) -> Homepage` (raises `httpx.HTTPError`), `propose_slug(url: str) -> str`, and `propose_name(homepage: Homepage) -> str`.
- Produces, in `sermon_crawler.sources.church_config`: `toml_string(text: str) -> str`, `render_entry(slug: str, name: str, detection: Detection) -> str`, and `appended(original: bytes | None, entry: str) -> bytes`.
- Produces, in `sermon_crawler.storage.atomic`: `write_atomic_bytes(path: Path, data: bytes) -> None`.
- Produces, in `sermon_crawler.app.add`: `AddRequest(url: str, config_path: Path, slug: str | None = None, name: str | None = None, dry_run: bool = False)`, frozen; and `async add_church(request, *, client, clock, out: TextIO, adapters: Mapping[str, Adapter] = ADAPTERS) -> ExitCode`.
- Produces, in `sermon_crawler.cli`: the subcommand `add URL [--slug S] [--name N] [--dry-run]` and the seam `async _add(request: AddRequest) -> ExitCode`.

- [x] **Step 1: Write the failing helper tests**

Create `tests/sources/test_homepage.py`:

```python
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
    ],
)
def test_normalize_url_assumes_https(text: str, url: str) -> None:
    assert normalize_url(text) == url


@pytest.mark.parametrize("text", ["", "https://", "ftp://grace.example.org", "grace example.org"])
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
```

Add to `tests/sources/test_church_config.py`, with these imports: `tomllib`; `from hypothesis import given`; `from hypothesis import strategies as st`; `from pydantic import BaseModel`; `Detection` from `sermon_crawler.sources.protocol`; and `appended`, `render_entry`, `toml_string` from `sermon_crawler.sources.church_config`.

```python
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


@pytest.mark.parametrize(
    ("original", "expected"),
    [
        (None, b"E\n"),
        (b"", b"E\n"),
        (b"a = 1\n", b"a = 1\n\nE\n"),
        (b"a = 1", b"a = 1\n\nE\n"),
        (b"a = 1\r\n", b"a = 1\r\n\r\nE\r\n"),
    ],
)
def test_appended_adds_the_entry_after_a_blank_line_in_the_files_line_endings(
    original: bytes | None, expected: bytes
) -> None:
    assert appended(original, "E\n") == expected
```

Add to `tests/storage/test_atomic.py`, importing `write_atomic_bytes`:

```python
def test_write_atomic_bytes_writes_exactly_the_bytes_and_leaves_no_temp_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "churches.toml"
    data = b"\xef\xbb\xbf# BOM and CRLF kept\r\n"
    write_atomic_bytes(path, data)
    assert path.read_bytes() == data
    assert list(tmp_path.iterdir()) == [path]
```

- [x] **Step 2: Run the helper tests to verify they fail**

Run: `uv run pytest --no-testmon tests/sources/test_homepage.py tests/sources/test_church_config.py tests/storage/test_atomic.py -q`
Expected: FAIL with `ImportError` for `sermon_crawler.sources.homepage`, `toml_string`, and `write_atomic_bytes`.

- [x] **Step 3: Write the homepage helpers**

Create `src/sermon_crawler/sources/homepage.py`:

```python
"""A church's homepage, and the slug and name proposed from it (extension spec 4.3)."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx
from selectolax.parser import HTMLParser

from sermon_crawler.clock import Clock
from sermon_crawler.domain.naming import sanitize_field
from sermon_crawler.http import request_with_retry
from sermon_crawler.sources.protocol import Homepage

_NOT_SLUG = re.compile(r"[^a-z0-9]+")


def normalize_url(text: str) -> str:
    """The address to fetch; ``https://`` is assumed when none is given (plan Decision 13)."""
    text = text.strip()
    if "://" not in text:
        text = f"https://{text}"
    parts = urlsplit(text)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or any(char.isspace() for char in text)
    ):
        msg = f"{text!r} is not a web address"
        raise ValueError(msg)
    return text


async def fetch_homepage(url: str, client: httpx.AsyncClient, clock: Clock) -> Homepage:
    """GET ``url``, following redirects; raises httpx.HTTPError when it is unreachable (E39)."""
    response = await request_with_retry(client, "GET", url, clock=clock)
    return Homepage(url=str(response.url), html=response.text)


def propose_slug(url: str) -> str:
    """The host's first label without ``www.``: ``www.gracechurch.example`` -> ``gracechurch``."""
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    return _NOT_SLUG.sub("-", host.split(".")[0]).strip("-") or "church"


def propose_name(homepage: Homepage) -> str:
    """``og:site_name``, else ``<title>``, made folder-safe; else the host without ``www.``."""
    tree = HTMLParser(homepage.html)
    meta = tree.css_first('meta[property="og:site_name"]')
    title = tree.css_first("title")
    for candidate in (
        meta.attributes.get("content") if meta is not None else None,
        title.text() if title is not None else None,
    ):
        name = sanitize_field(candidate or "")
        if name:
            return name
    host = (urlsplit(homepage.url).hostname or "").removeprefix("www.")
    return sanitize_field(host) or "church"
```

- [x] **Step 4: Write the entry renderer and appender**

Add to `src/sermon_crawler/sources/church_config.py`, importing `Detection` from `sermon_crawler.sources.protocol`:

```python
def toml_string(text: str) -> str:
    """``text`` as a TOML basic string (plan Decision 15).

    TOML forbids raw control characters, U+007F included, inside a basic string.
    """
    out: list[str] = []
    for char in text:
        if char in '"\\':
            out.append("\\" + char)
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04X}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def _toml_value(value: object) -> str:
    if isinstance(value, bool):  # before int: bool is a subclass of int
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return toml_string(value)
    msg = f"cannot write a {type(value).__name__} option value to {CONFIG_FILENAME}"
    raise TypeError(msg)


def render_entry(slug: str, name: str, detection: Detection) -> str:
    """The ``[churches.<slug>]`` table for a detected church, ending in a newline.

    Only options that differ from their defaults are written, so an entry stays short and
    a church picks up a better default from a later version.
    """
    lines = [
        f"[churches.{slug}]",
        f"name = {toml_string(name)}",
        f"url = {toml_string(detection.url)}",
        f"adapter = {toml_string(detection.adapter)}",
    ]
    options = detection.options.model_dump(mode="json", exclude_defaults=True)
    if options:
        lines += ["", f"[churches.{slug}.options]"]
        lines += [f"{key} = {_toml_value(value)}" for key, value in options.items()]
    return "\n".join(lines) + "\n"


def appended(original: bytes | None, entry: str) -> bytes:
    """``original`` with ``entry`` after one blank line, in the file's own line endings."""
    if not original:
        return entry.encode("utf-8")
    newline = b"\r\n" if b"\r\n" in original else b"\n"
    body = entry.encode("utf-8").replace(b"\n", newline)
    separator = b"" if original.endswith(newline) else newline
    return original + separator + newline + body
```

- [x] **Step 5: Write `write_atomic_bytes` on the same temp-then-replace core**

Replace the body of `src/sermon_crawler/storage/atomic.py` after its imports. The text writer's behavior is unchanged, and the bytes writer shares its cleanup.

```python
def _replace(path: Path, fill: Callable[[Path], None]) -> None:
    """Have ``fill`` write a temp file beside ``path``, then replace ``path`` with it.

    On any failure, including the final replace (e.g. the file is open in Excel), the
    temp file is removed and the exception propagates; ``path`` keeps its old content.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.tmp")
    try:
        fill(temp)
        temp.replace(path)
    except BaseException:
        # A failing cleanup must not mask the error that got us here.
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)
        raise


def write_atomic(path: Path, write: Callable[[TextIO], None], *, encoding: str = "utf-8") -> None:
    """Write text via ``write`` so that readers never see a half-written ``path``."""

    def fill(temp: Path) -> None:
        with temp.open("w", encoding=encoding, newline="") as handle:
            write(handle)
            handle.flush()
            os.fsync(handle.fileno())

    _replace(path, fill)


def write_atomic_bytes(path: Path, data: bytes) -> None:
    """Replace ``path`` with exactly ``data``, so that readers never see a half-written file."""

    def fill(temp: Path) -> None:
        with temp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

    _replace(path, fill)
```

Run: `uv run pytest --no-testmon tests/sources tests/storage/test_atomic.py -q`
Expected: PASS.

- [x] **Step 6: Write the failing `add` tests**

Create `tests/app/test_add.py`:

```python
"""``sermons add`` (extension spec section 4.3; E39-E42)."""

from __future__ import annotations

import io
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, Field

from sermon_crawler.app.add import AddRequest, add_church
from sermon_crawler.app.context import ExitCode
from sermon_crawler.clock import Clock
from sermon_crawler.domain.church import Church
from sermon_crawler.sources.church_config import load_church_config
from sermon_crawler.sources.protocol import (
    Adapter,
    Detection,
    Homepage,
    NotDetected,
    SermonSource,
)
from sermon_crawler.sources.registry import ADAPTERS
from tests.fakes import FakeClock

HOMEPAGE = (
    '<html><head><meta property="og:site_name" content="Grace Fellowship">'
    "<title>Home | Grace Fellowship</title></head><body></body></html>"
)
GRACE_ENTRY = (
    "[churches.grace]\n"
    'name = "Grace Fellowship"\n'
    'url = "https://grace.example.org"\n'
    'adapter = "loud-wordpress"\n'
)


@dataclass
class Site:
    """A church website: a homepage, plus the Loud REST endpoint while ``loud`` is True."""

    loud: bool = True
    reachable: bool = True
    requests: list[str] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(str(request.url))
        if not self.reachable:
            raise httpx.ConnectError("refused", request=request)
        if request.url.path == "/":
            return httpx.Response(200, text=HOMEPAGE)
        if request.url.path == "/wp-json/wp/v2/loud_sermon" and self.loud:
            return httpx.Response(200, json=[])
        return httpx.Response(404)


@dataclass(frozen=True)
class Added:
    code: ExitCode
    output: str


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    listing_path: str = "/sermons"
    page_size: int = Field(default=10, ge=1)


def fake_adapter(
    name: str, calls: list[str], *, detects: bool, options: BaseModel | None = None
) -> Adapter:
    async def detect(
        homepage: Homepage, client: httpx.AsyncClient, clock: Clock
    ) -> Detection | NotDetected:
        calls.append(name)
        if not detects:
            return NotDetected(name, "not this one")
        return Detection(adapter=name, url=homepage.origin, options=options or Options())

    def make_source(
        church: Church, opts: BaseModel, client: httpx.AsyncClient, clock: Clock
    ) -> SermonSource:
        raise AssertionError("add never builds a source")

    return Adapter(name=name, options_model=Options, detect=detect, make_source=make_source)


async def add(
    site: Site,
    config: Path,
    *,
    adapters: Mapping[str, Adapter] = ADAPTERS,
    url: str = "grace.example.org",
    **fields: Any,
) -> Added:
    out = io.StringIO()
    transport = httpx.MockTransport(site.handler)
    async with httpx.AsyncClient(transport=transport, follow_redirects=True) as client:
        code = await add_church(
            AddRequest(url=url, config_path=config, **fields),
            client=client,
            clock=FakeClock(),
            out=out,
            adapters=adapters,
        )
    return Added(code, out.getvalue())


@pytest.fixture
def config(tmp_path: Path) -> Path:
    return tmp_path / "churches.toml"


async def test_a_loud_site_is_added_with_a_proposed_slug_and_name(config: Path) -> None:
    added = await add(Site(), config)
    assert added.code is ExitCode.OK, added.output
    assert config.read_text(encoding="utf-8") == GRACE_ENTRY
    assert "sermons fetch --church grace" in added.output
    [(slug, configured)] = load_church_config(config).items()
    assert (slug, configured.adapter.name) == ("grace", "loud-wordpress")


async def test_slug_and_name_can_be_overridden(config: Path) -> None:
    added = await add(Site(), config, slug="grace-fellowship", name="Grace Downtown")
    assert added.code is ExitCode.OK, added.output
    assert load_church_config(config)["grace-fellowship"].church.name == "Grace Downtown"


async def test_a_dry_run_prints_the_entry_and_writes_nothing(config: Path) -> None:
    added = await add(Site(), config, dry_run=True)
    assert added.code is ExitCode.OK
    assert GRACE_ENTRY in added.output
    assert "nothing was written" in added.output
    assert not config.exists()


async def test_appending_keeps_the_users_comments_and_line_endings(config: Path) -> None:
    original = (
        b"# my churches\r\n"
        b"[churches.other]\r\n"
        b'name = "Other Church"\r\n'
        b'url = "https://other.example.org"\r\n'
        b'adapter = "loud-wordpress"  # keep this comment\r\n'
    )
    config.write_bytes(original)
    added = await add(Site(), config)
    assert added.code is ExitCode.OK, added.output
    data = config.read_bytes()
    assert data.startswith(original)
    assert data[len(original) :] == b"\r\n" + GRACE_ENTRY.replace("\n", "\r\n").encode()
    assert list(load_church_config(config)) == ["other", "grace"]


async def test_detection_runs_in_registry_order_and_stops_at_the_first_match(
    config: Path,
) -> None:
    calls: list[str] = []
    adapters = {
        "first": fake_adapter("first", calls, detects=False),
        "second": fake_adapter("second", calls, detects=True),
        "third": fake_adapter("third", calls, detects=True),
    }
    added = await add(Site(), config, adapters=adapters, dry_run=True)
    assert added.code is ExitCode.OK
    assert calls == ["first", "second"]
    assert 'adapter = "second"' in added.output


async def test_detected_options_are_written_and_load_back(config: Path) -> None:
    detected = Options(listing_path="/talks")
    adapters = {"second": fake_adapter("second", [], detects=True, options=detected)}
    added = await add(Site(), config, adapters=adapters)
    assert added.code is ExitCode.OK, added.output
    text = config.read_text(encoding="utf-8")
    assert text.endswith('\n\n[churches.grace.options]\nlisting_path = "/talks"\n')
    assert load_church_config(config, adapters)["grace"].options == detected


async def test_an_invalid_existing_config_exits_2_before_any_request(config: Path) -> None:
    config.write_text("[churches.grace\n", encoding="utf-8")
    site = Site()
    added = await add(site, config)
    assert added.code is ExitCode.USAGE
    assert "not valid TOML" in added.output
    assert site.requests == []


@pytest.mark.parametrize(
    "fields",
    [{"slug": "Grace!"}, {"name": "Grace: Fellowship"}, {"url": "not a web address"}],
)
async def test_a_bad_slug_name_or_url_exits_2_before_any_request(
    config: Path, fields: dict[str, str]
) -> None:
    site = Site()
    added = await add(site, config, **fields)
    assert added.code is ExitCode.USAGE
    assert site.requests == []
    assert not config.exists()


async def test_e39_an_unreachable_site_exits_1_and_writes_nothing(config: Path) -> None:
    added = await add(Site(reachable=False), config)
    assert added.code is ExitCode.ERRORS
    assert "Could not reach https://grace.example.org" in added.output
    assert not config.exists()


async def test_e40_an_unrecognized_site_exits_1_listing_each_check(config: Path) -> None:
    adapters = {
        "first": fake_adapter("first", [], detects=False),
        "second": fake_adapter("second", [], detects=False),
    }
    added = await add(Site(), config, adapters=adapters)
    assert added.code is ExitCode.ERRORS
    assert "  first: not this one" in added.output
    assert "  second: not this one" in added.output
    assert not config.exists()


async def test_e40_a_site_without_the_loud_plugin_names_the_failed_probe(config: Path) -> None:
    added = await add(Site(loud=False), config)
    assert added.code is ExitCode.ERRORS
    assert (
        "loud-wordpress: GET /wp-json/wp/v2/loud_sermon?per_page=1 answered HTTP 404"
        in added.output
    )


async def test_e41_a_slug_already_configured_exits_2_and_leaves_the_file_alone(
    config: Path,
) -> None:
    original = GRACE_ENTRY.replace("Grace Fellowship", "Grace Old").encode()
    config.write_bytes(original)
    added = await add(Site(), config)
    assert added.code is ExitCode.USAGE
    assert "--slug" in added.output
    assert config.read_bytes() == original


async def test_e42_an_entry_that_breaks_the_file_is_rolled_back_byte_for_byte(
    config: Path,
) -> None:
    original = (
        b"# keep me\n"
        b"[churches.first]\n"
        b'name = "Grace Fellowship"\n'
        b'url = "https://first.example.org"\n'
        b'adapter = "loud-wordpress"\n'
    )
    config.write_bytes(original)
    added = await add(Site(), config)  # proposes "Grace Fellowship", which is taken
    assert added.code is ExitCode.ERRORS
    assert "restored" in added.output
    assert config.read_bytes() == original


async def test_e42_rolling_back_a_file_that_add_created_removes_it(config: Path) -> None:
    # model_construct skips validation, so this proposal fails only when the file reloads.
    broken = Options.model_construct(page_size=0)
    adapters = {"x": fake_adapter("x", [], detects=True, options=broken)}
    added = await add(Site(), config, adapters=adapters)
    assert added.code is ExitCode.ERRORS
    assert "restored" in added.output
    assert not config.exists()
```

- [x] **Step 7: Run the `add` tests to verify they fail**

Run: `uv run pytest --no-testmon tests/app/test_add.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'sermon_crawler.app.add'`.

- [x] **Step 8: Write `add_church`**

Create `src/sermon_crawler/app/add.py`:

```python
"""``sermons add``: recognize a church's website and write its settings entry (ext spec 4.3)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

import httpx

from sermon_crawler.app.context import ExitCode
from sermon_crawler.clock import Clock
from sermon_crawler.sources.church_config import (
    ConfigInvalid,
    ConfigMissing,
    appended,
    is_valid_slug,
    load_church_config,
    name_problem,
    render_entry,
)
from sermon_crawler.sources.homepage import (
    fetch_homepage,
    normalize_url,
    propose_name,
    propose_slug,
)
from sermon_crawler.sources.protocol import Adapter, Detection, Homepage, NotDetected
from sermon_crawler.sources.registry import ADAPTERS
from sermon_crawler.storage.atomic import write_atomic_bytes


@dataclass(frozen=True)
class AddRequest:
    """What ``sermons add`` was asked to do."""

    url: str
    config_path: Path
    slug: str | None = None
    name: str | None = None
    dry_run: bool = False


async def add_church(
    request: AddRequest,
    *,
    client: httpx.AsyncClient,
    clock: Clock,
    out: TextIO,
    adapters: Mapping[str, Adapter] = ADAPTERS,
) -> ExitCode:
    """Detect the site's platform, print its entry, and append it to the config (E39-E42)."""

    def say(line: str) -> None:
        print(line, file=out)

    path = request.config_path
    try:  # everything that needs no network first, as fetch does (E1, E37)
        existing = load_church_config(path, adapters) if path.exists() else {}
        url = normalize_url(request.url)
        _check_overrides(request)
    except (ConfigInvalid, ValueError) as exc:
        say(f"error: {exc}")
        return ExitCode.USAGE
    try:
        homepage = await fetch_homepage(url, client, clock)
    except httpx.HTTPError as exc:  # E39
        say(f"Could not reach {url}: {type(exc).__name__}: {exc}")
        return ExitCode.ERRORS
    detection, rejections = await _detect(homepage, client, clock, adapters)
    if detection is None:  # E40
        say(f"No supported platform was recognized at {homepage.url}:")
        for rejection in rejections:
            say(f"  {rejection.adapter}: {rejection.reason}")
        return ExitCode.ERRORS
    slug = request.slug or propose_slug(detection.url)
    entry = render_entry(slug, request.name or propose_name(homepage), detection)
    say(f"Recognized a {detection.adapter} site. Its entry for {path}:")
    say("")
    out.write(entry)
    say("")
    if request.dry_run:
        say("Dry run: nothing was written.")
        return ExitCode.OK
    if slug in existing:  # E41
        say(f"error: {path} already has a church with the slug {slug!r}; pick another with --slug")
        return ExitCode.USAGE
    return _append(path, entry, slug, adapters, say)


def _check_overrides(request: AddRequest) -> None:
    """``--slug`` and ``--name`` follow the config's own rules (plan Decision 11)."""
    if request.slug is not None and not is_valid_slug(request.slug):
        msg = f"--slug {request.slug!r} must be lowercase letters and digits with single hyphens"
        raise ValueError(msg)
    if request.name is not None:
        problem = name_problem(request.name)
        if problem is not None:
            msg = f"--name {problem}"
            raise ValueError(msg)


async def _detect(
    homepage: Homepage,
    client: httpx.AsyncClient,
    clock: Clock,
    adapters: Mapping[str, Adapter],
) -> tuple[Detection | None, list[NotDetected]]:
    """The first adapter, in registry order, whose detector recognizes the site."""
    rejections: list[NotDetected] = []
    for adapter in adapters.values():
        result = await adapter.detect(homepage, client, clock)
        if isinstance(result, Detection):
            return result, rejections
        rejections.append(result)
    return None, rejections


def _append(
    path: Path,
    entry: str,
    slug: str,
    adapters: Mapping[str, Adapter],
    say: Callable[[str], None],
) -> ExitCode:
    """Append ``entry`` as text, keeping the user's comments; undo it if the file breaks (E42)."""
    original = path.read_bytes() if path.exists() else None
    write_atomic_bytes(path, appended(original, entry))
    try:
        load_church_config(path, adapters)
    except (ConfigInvalid, ConfigMissing) as exc:
        if original is None:
            path.unlink(missing_ok=True)
        else:
            write_atomic_bytes(path, original)
        say(f"error: the new entry made {path} invalid, so it was restored as it was: {exc}")
        return ExitCode.ERRORS
    say(f"Added {slug} to {path}. Download its sermons with: sermons fetch --church {slug}")
    return ExitCode.OK
```

Run: `uv run pytest --no-testmon tests/app/test_add.py -q`
Expected: PASS.

- [x] **Step 9: Write the failing CLI tests**

Add to `tests/test_cli.py`, importing `AddRequest` from `sermon_crawler.app.add`:

```python
@pytest.fixture
def add_requests(monkeypatch: pytest.MonkeyPatch) -> list[AddRequest]:
    seen: list[AddRequest] = []

    async def fake_add(request: AddRequest) -> ExitCode:
        seen.append(request)
        return ExitCode.OK

    monkeypatch.setattr(cli, "_add", fake_add)
    return seen


def test_add_turns_flags_into_a_request(add_requests: list[AddRequest], tmp_path: Path) -> None:
    other = tmp_path / "x.toml"
    argv = [
        "--config", str(other), "add", "grace.example.org",
        "--slug", "grace", "--name", "Grace", "--dry-run",
    ]  # fmt: skip
    assert cli.main(argv) == 0
    assert add_requests == [
        AddRequest(
            url="grace.example.org", config_path=other, slug="grace", name="Grace", dry_run=True
        )
    ]


def test_add_works_without_a_church_config(add_requests: list[AddRequest]) -> None:
    Path("churches.toml").unlink()
    assert cli.main(["add", "grace.example.org"]) == 0
    assert add_requests[0].config_path == Path("churches.toml")


def test_add_returns_its_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fails(request: AddRequest) -> ExitCode:
        return ExitCode.ERRORS

    monkeypatch.setattr(cli, "_add", fails)
    assert cli.main(["add", "grace.example.org"]) == int(ExitCode.ERRORS)


def test_add_reports_an_unexpected_failure_instead_of_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def crashes(request: AddRequest) -> ExitCode:
        raise PermissionError("churches.toml is open in another program")

    monkeypatch.setattr(cli, "_add", crashes)
    assert cli.main(["add", "grace.example.org"]) == int(ExitCode.ERRORS)
    assert "error: PermissionError: churches.toml is open" in capsys.readouterr().err
```

Run: `uv run pytest --no-testmon tests/test_cli.py -q`
Expected: FAIL. `add` is not a command.

- [x] **Step 10: Wire `add` into the CLI**

In `src/sermon_crawler/cli.py`, import `AddRequest` and `add_church` from `sermon_crawler.app.add`. In `build_parser`, after the `churches` subparser, add:

```python
    add = commands.add_parser(
        "add", help="recognize a church's website and add it to the settings file"
    )
    add.add_argument("url", help="the church's website, e.g. https://grace.example.org")
    add.add_argument("--slug", help="its name on the command line (default: from the domain)")
    add.add_argument("--name", help="its display and folder name (default: from the website)")
    add.add_argument("--dry-run", action="store_true", help="print the entry; write nothing")
```

In `main`, handle `add` right after `parse_args`, before the config is loaded, because `add` may create the file (E36's remedy):

```python
    if args.command == "add":
        configure_logging()
        request = AddRequest(
            url=args.url,
            config_path=args.config,
            slug=args.slug,
            name=args.name,
            dry_run=args.dry_run,
        )
        try:
            return int(asyncio.run(_add(request)))
        except KeyboardInterrupt:
            return int(ExitCode.INTERRUPTED)
        except Exception as exc:  # SystemExit and the like are BaseExceptions and pass through
            return _crashed("add.crashed", exc)
```

`add` gets the same crash fallback as `fetch`, so a failure `add_church` does not handle itself (an `OSError` or `PermissionError` when `churches.toml` is open in another program) prints `error: ...` and exits 1 instead of a traceback. Move the existing `fetch` fallback into a helper and call it from both places. Replace the last two `except` clauses of `main`'s `fetch` path with `except Exception as exc: return _crashed("fetch.crashed", exc)`, keeping its `KeyboardInterrupt` clause:

```python
def _crashed(event: str, exc: Exception) -> int:
    """Log an unhandled failure and print what each crashed step did; exit code 1."""
    structlog.get_logger().exception(event)
    for crash in crashes_of(exc):  # several steps can crash together: say what each did
        print(f"error: {type(crash).__name__}: {crash}", file=sys.stderr)
    return int(ExitCode.ERRORS)
```

Add the seam beside `_fetch`:

```python
async def _add(request: AddRequest) -> ExitCode:
    """Build the real HTTP client and run ``sermons add``; tests replace this seam."""
    async with _client(HTTP_TIMEOUT_SECONDS) as client:
        return await add_church(request, client=client, clock=SystemClock(), out=sys.stdout)
```

- [x] **Step 11: Run the tests to verify they pass**

Run: `uv run pytest --no-testmon tests/test_cli.py tests/app/test_add.py -q`
Expected: PASS.

- [x] **Step 12: Run the gate**

Run the gate command.
Expected: PASS.

- [x] **Step 13: Commit**

```bash
git add src tests
git commit -m "feat: add sermons add to detect a Loud site and write its config entry"
```

> **As built (`9df2ada`):** diverged — test_add.py annotates the parametrized `fields` as dict[str, Any] instead of dict[str, str]; reason: mypy strict rejects the **fields splat otherwise.

---

### Task 7: The error-row fitness test covers both specs

Ext §7: "Each row gets one test named after it." The fitness test reads only the base spec today, so E36–E54 are unchecked. It now reads both specs. M4 and M5 rows are listed as pending, and a pending row that already has a test fails the check, so each later milestone must take its rows off the list (Decision 18).

**Files:**

- Modify: `tests/fitness/test_error_rows_have_tests.py`

**Interfaces:**

- Consumes: the `test_e36_...` through `test_e42_...` tests (Tasks 5 and 6) and the `test_e54_...` tests (Task 3).
- Produces: `SPECS: tuple[Path, ...]` and `PENDING: frozenset[int]` in that module.

- [x] **Step 1: Write the failing checks**

In `tests/fitness/test_error_rows_have_tests.py`, replace the `SPEC = ...` line with:

```python
SPECS = (
    ROOT / "docs" / "superpowers" / "specs" / "2026-10-01-sermon-crawler-design.md",
    ROOT / "docs" / "superpowers" / "specs" / "2026-10-02-sermon-crawler-multi-church-design.md",
)
#: Rows whose milestone has not been built yet: Rock RMS E43-E46 and the unknown audio
#: format E51 (M4); podcast RSS E47-E50 and ffmpeg E52-E53 (M5). A milestone removes its rows
#: here when their tests land; the check below fails until it does.
PENDING = frozenset(range(43, 54))
```

Replace `spec_rows`, `test_the_spec_table_was_found`, and `test_every_error_row_has_a_test` with:

```python
def spec_rows() -> set[int]:
    rows: set[int] = set()
    for spec in SPECS:
        text = spec.read_text(encoding="utf-8")
        rows |= {int(n) for n in re.findall(r"^\| E(\d+) \|", text, flags=re.MULTILINE)}
    return rows


def test_the_spec_tables_were_found() -> None:
    assert spec_rows() == set(range(1, 55))


def test_every_error_row_has_a_test() -> None:
    assert sorted(spec_rows() - PENDING - rows_with_tests()) == []


def test_no_pending_row_already_has_a_test() -> None:
    """A row whose test has landed must leave PENDING, so the pending list only shrinks."""
    assert sorted(PENDING & rows_with_tests()) == []
```

In the module docstring, change `every error-handling row E1-E35` to `every error-handling row in both specs (E1-E54, less the rows of milestones not yet built)`.

- [x] **Step 2: Run the fitness tests**

Run: `uv run pytest --no-testmon tests/fitness -q`
Expected: PASS. If `test_every_error_row_has_a_test` lists a row between 36 and 42 or 54, that row's test is missing or misnamed: find which task owns it, and add or rename the test there.

To see the checks catch a gap, temporarily rename `test_e41_a_slug_already_configured_exits_2_and_leaves_the_file_alone` in `tests/app/test_add.py` to drop its `e41_` prefix. `test_every_error_row_has_a_test` should then fail with `[41]`. Restore the name.

- [x] **Step 3: Run the gate**

Run the gate command.
Expected: PASS.

- [x] **Step 4: Commit**

```bash
git add tests/fitness/test_error_rows_have_tests.py
git commit -m "test(fitness): check error rows from both specs, with M4-M5 rows pending"
```

> **As built (`6394fcc`):** matches plan.

---

### Task 8: The leak guard, its baseline, and the pre-commit hook

Ext §8.2. For each church in `churches.toml`, the needles are the slug, the name, and the URL's host without `www.`, matched case-insensitively, plus the word-joining variants of Decision 16. The guard scans every tracked path and its content, and fails on a hit outside the baseline, or on a baseline entry that no longer hits (the list can only shrink). With no `churches.toml` (CI) it skips. A pre-commit hook runs the same check on staged files. The core is one script that both the hook and the fitness test use (Decision 19).

This task comes after every other code task so that the baseline it generates lists the final M3 tree.

**Files:**

- Create: `scripts/leak_guard.py`, `tests/fitness/test_no_church_leaks.py`, `tests/fitness/leak_baseline.txt`
- Modify: `tests/fitness/conftest.py`, `pyproject.toml`, `.pre-commit-config.yaml`
- Create (local only; gitignored since Task 5): `churches.toml`

**Interfaces:**

- Consumes: nothing from `src/`. The guard reads `churches.toml` with `tomllib` alone (Decision 16). Step 5 generates the baseline from the tracked files, so it needs the tree that Tasks 1–7 leave committed (Task 5 deletes `sources/churches.py`, Tasks 5–7 add files).
- Produces, in `scripts/leak_guard.py`:
  - `BASELINE_ENTRY = "tests/fitness/leak_baseline.txt"`.
  - `needles(config_text: str) -> frozenset[str]` and `hits(text: str, needles: Iterable[str]) -> list[str]`.
  - `Finding(path: str, needles: tuple[str, ...])` and `Report(leaks: tuple[Finding, ...], stale: tuple[str, ...])`, both frozen.
  - `scan(paths: Iterable[str], root: Path, needles: frozenset[str]) -> list[Finding]`.
  - `read_baseline(path: Path) -> set[str]` and `tracked_files(root: Path) -> list[str]`.
  - `check(paths: Iterable[str], root: Path, needles: frozenset[str], baseline: set[str], *, full: bool) -> Report`.
  - `main(argv: Sequence[str] | None = None, *, root: Path = ROOT) -> int`.
- Produces: the pytest marker `local_config`, the only mark under which a fitness test may skip.

- [x] **Step 1: Write the failing tests**

Create `tests/fitness/test_no_church_leaks.py`:

```python
"""Extension spec section 8.2: no tracked file names a configured church, outside the baseline."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
GUARD_PATH = ROOT / "scripts" / "leak_guard.py"


def _load_guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("leak_guard", GUARD_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load_guard()

CONFIG = (
    "[churches.grace-fellowship]\n"
    'name = "Grace Fellowship"\n'
    'url = "https://www.gracefellowship.example.org"\n'
    'adapter = "loud-wordpress"\n'
)
NEEDLES = guard.needles(CONFIG)


def test_needles_are_the_slug_name_and_host_in_every_joining() -> None:
    assert frozenset(
        {
            "grace-fellowship",
            "grace_fellowship",
            "grace fellowship",
            "gracefellowship",
            "gracefellowship.example.org",
        }
    ) == NEEDLES


def test_matching_ignores_case() -> None:
    assert guard.hits("See GRACEFELLOWSHIP.EXAMPLE.ORG", NEEDLES) == [
        "gracefellowship",
        "gracefellowship.example.org",
    ]


def test_a_hit_in_a_path_or_in_content_is_found(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text("We visited Grace Fellowship.", encoding="utf-8")
    (tmp_path / "grace_fellowship").mkdir()
    (tmp_path / "grace_fellowship" / "page.html").write_text("<p>nothing</p>", encoding="utf-8")
    (tmp_path / "clean.txt").write_text("nothing here", encoding="utf-8")
    paths = ["notes.md", "grace_fellowship/page.html", "clean.txt"]
    found = guard.scan(paths, tmp_path, NEEDLES)
    assert [finding.path for finding in found] == ["notes.md", "grace_fellowship/page.html"]


def test_a_tracked_file_deleted_from_the_working_tree_is_checked_by_path_only(
    tmp_path: Path,
) -> None:
    assert guard.scan(["gone.txt"], tmp_path, NEEDLES) == []


def test_a_hit_outside_the_baseline_is_a_leak(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("grace-fellowship", encoding="utf-8")
    report = guard.check(["a.md"], tmp_path, NEEDLES, set(), full=True)
    assert [finding.path for finding in report.leaks] == ["a.md"]


def test_a_baseline_entry_without_a_hit_is_stale_so_the_baseline_only_shrinks(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.md").write_text("grace-fellowship", encoding="utf-8")
    (tmp_path / "b.md").write_text("clean now", encoding="utf-8")
    report = guard.check(["a.md", "b.md"], tmp_path, NEEDLES, {"a.md", "b.md"}, full=True)
    assert report.leaks == ()
    assert report.stale == ("b.md",)


def test_checking_only_some_files_reports_no_stale_entries(tmp_path: Path) -> None:
    (tmp_path / "b.md").write_text("clean", encoding="utf-8")
    report = guard.check(["b.md"], tmp_path, NEEDLES, {"a.md"}, full=False)
    assert report == guard.Report(leaks=(), stale=())


def test_the_baseline_file_itself_is_never_scanned(tmp_path: Path) -> None:
    baseline = tmp_path / guard.BASELINE_ENTRY
    baseline.parent.mkdir(parents=True)
    baseline.write_text("grace_fellowship/page.html\n", encoding="utf-8")
    report = guard.check([guard.BASELINE_ENTRY], tmp_path, NEEDLES, set(), full=True)
    assert report == guard.Report(leaks=(), stale=())


def test_the_baseline_ignores_comments_and_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / "baseline.txt"
    path.write_text("# why\n\nnotes.md\n", encoding="utf-8")
    assert guard.read_baseline(path) == {"notes.md"}


def test_main_skips_without_a_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert guard.main(["anything.md"], root=tmp_path) == 0
    assert "no churches.toml" in capsys.readouterr().out


def test_main_fails_on_a_staged_leak_and_names_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "churches.toml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "notes.md").write_text("Grace Fellowship", encoding="utf-8")
    (tmp_path / "clean.md").write_text("clean", encoding="utf-8")
    assert guard.main(["clean.md"], root=tmp_path) == 0
    assert guard.main(["notes.md"], root=tmp_path) == 1
    assert "notes.md" in capsys.readouterr().out


def test_main_fails_cleanly_on_a_churches_toml_that_is_not_valid_toml(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "churches.toml").write_text("[churches.grace\nname = ", encoding="utf-8")
    assert guard.main(["clean.md"], root=tmp_path) == 1
    assert "not valid TOML" in capsys.readouterr().out


def test_needles_are_empty_without_a_churches_table() -> None:
    assert guard.needles('title = "nothing configured"\n') == frozenset()


@pytest.mark.local_config
def test_no_tracked_file_names_a_configured_church() -> None:
    config = ROOT / "churches.toml"
    if not config.exists():
        pytest.skip("no churches.toml in the repo root (as in CI), so there is nothing to find")
    report = guard.check(
        guard.tracked_files(ROOT),
        ROOT,
        guard.needles(config.read_text(encoding="utf-8-sig")),
        guard.read_baseline(ROOT / guard.BASELINE_ENTRY),
        full=True,
    )
    assert [finding.path for finding in report.leaks] == []
    assert report.stale == ()
```

- [x] **Step 2: Let a `local_config` fitness test skip, and only that one**

In `pyproject.toml`, add to `[tool.pytest.ini_options] markers`:

```toml
    "local_config: reads the developer's own churches.toml; skips without one, as in CI",
```

In `tests/fitness/conftest.py`, change the condition and the docstring:

```python
"""Fitness functions fail closed: a skipped fitness test is a failed one.

A green run must mean the architecture and error-row checks actually executed. Without
this, a stray ``skip`` or ``skipif`` would turn a broken boundary into a passing run. The one
exception is a test marked ``local_config``: it reads the developer's own ``churches.toml``,
which CI does not have (extension spec section 8.2), so it may skip.
"""
```

```python
    report = outcome.get_result()
    allowed = item.get_closest_marker("local_config") is not None
    if report.skipped and not hasattr(report, "wasxfail") and not allowed:
```

- [x] **Step 3: Run the tests to verify they fail**

Run: `uv run pytest --no-testmon tests/fitness/test_no_church_leaks.py -q`
Expected: FAIL at collection, because `scripts/leak_guard.py` does not exist.

- [x] **Step 4: Write the guard**

Create `scripts/leak_guard.py`:

```python
"""Fail when a tracked file's path or content names a configured church (ext spec 8.2).

The needles come from ``churches.toml``: each church's slug, its name, and its website's
host without ``www.``, matched case-insensitively. A slug or name also matches with its
words joined by a hyphen, an underscore, a space, or nothing, so a ``grace_fellowship``
folder and ``GraceFellowship`` in prose count as well.

With file arguments (the pre-commit hook passes the staged files), only those are checked.
With none, every tracked file is checked, and so is the baseline, whose every entry must
still hit: the baseline can only shrink. The baseline file itself is never scanned.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
BASELINE_ENTRY = "tests/fitness/leak_baseline.txt"
_SEPARATORS = re.compile(r"[\s_-]+")
_JOINERS = ("-", "_", " ", "")


@dataclass(frozen=True)
class Finding:
    """A path whose name or content holds at least one needle."""

    path: str
    needles: tuple[str, ...]


@dataclass(frozen=True)
class Report:
    """Hits outside the baseline, and baseline entries that no longer hit."""

    leaks: tuple[Finding, ...]
    stale: tuple[str, ...]


def needles(config_text: str) -> frozenset[str]:
    """Every string that would identify a church in ``config_text`` (case-folded)."""
    found: set[str] = set()
    churches = tomllib.loads(config_text).get("churches", {})
    for slug, entry in churches.items() if isinstance(churches, dict) else ():
        fields = entry if isinstance(entry, dict) else {}
        for label in (str(slug), str(fields.get("name", ""))):
            words = [word for word in _SEPARATORS.split(label.casefold()) if word]
            if words:
                found.update(joiner.join(words) for joiner in _JOINERS)
        host = (urlsplit(str(fields.get("url", ""))).hostname or "").removeprefix("www.")
        if host:
            found.add(host)
    return frozenset(found)


def hits(text: str, needles: Iterable[str]) -> list[str]:
    """The needles that occur in ``text``, ignoring case, sorted."""
    folded = text.casefold()
    return sorted(needle for needle in needles if needle in folded)


def scan(paths: Iterable[str], root: Path, needles: frozenset[str]) -> list[Finding]:
    """Check each path's name, and its content when it exists, in the order given."""
    findings: list[Finding] = []
    for path in paths:
        text = path
        file = root / path
        if file.is_file():
            text += "\n" + file.read_bytes().decode("utf-8", errors="replace")
        found = hits(text, needles)
        if found:
            findings.append(Finding(path, tuple(found)))
    return findings


def read_baseline(path: Path) -> set[str]:
    """The paths allowed to name a church; ``#`` lines are comments."""
    if not path.exists():
        return set()
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def tracked_files(root: Path) -> list[str]:
    """Every path git tracks under ``root``, with forward slashes."""
    listing = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True
    )
    return [path for path in listing.stdout.decode("utf-8").split("\0") if path]


def check(
    paths: Iterable[str],
    root: Path,
    needles: frozenset[str],
    baseline: set[str],
    *,
    full: bool,
) -> Report:
    """Scan ``paths``; with ``full``, also report baseline entries that no longer hit."""
    findings = scan((p for p in paths if p != BASELINE_ENTRY), root, needles)
    leaks = tuple(finding for finding in findings if finding.path not in baseline)
    stale = tuple(sorted(baseline - {finding.path for finding in findings})) if full else ()
    return Report(leaks, stale)


def main(argv: Sequence[str] | None = None, *, root: Path = ROOT) -> int:
    """Exit 0 when nothing leaks, else 1; print each leak and each stale baseline entry."""
    args = list(sys.argv[1:] if argv is None else argv)
    config = root / "churches.toml"
    if not config.exists():
        print("leak guard: no churches.toml, so there are no church names to look for.")
        return 0
    try:
        found = needles(config.read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as error:
        print(f"leak guard: churches.toml is not valid TOML, so it cannot be checked: {error}")
        return 1
    full = not args
    paths = tracked_files(root) if full else [Path(arg).as_posix() for arg in args]
    report = check(
        paths,
        root,
        found,
        read_baseline(root / BASELINE_ENTRY),
        full=full,
    )
    for finding in report.leaks:
        print(f"{finding.path}: names {', '.join(finding.needles)}")
    for path in report.stale:
        print(f"{path}: no longer names a church; remove it from {BASELINE_ENTRY}")
    return 1 if report.leaks or report.stale else 0


if __name__ == "__main__":
    sys.exit(main())
```

Run: `uv run pytest --no-testmon tests/fitness/test_no_church_leaks.py -q`
Expected: every test PASSES except `test_no_tracked_file_names_a_configured_church`, which is SKIPPED (there is no `churches.toml` yet). The skip is allowed because of the `local_config` mark.

- [x] **Step 5: Create the local config and generate the baseline**

Create `churches.toml` in the repo root. It is gitignored since Task 5, and it is also the file real runs use:

```toml
[churches.grace-fellowship]
name = "Grace Fellowship"
url = "https://grace.example.org"
adapter = "loud-wordpress"
```

Check that the CLI accepts it, and that git ignores it:

```bash
uv run sermons churches
git check-ignore churches.toml
```

Expected: one tab-separated line, `grace-fellowship`, `Grace Fellowship`, `https://grace.example.org`, `loud-wordpress`; then `churches.toml`.

List the tracked files that hit:

```bash
uv run python -c "import sys; sys.path.insert(0, 'scripts'); import leak_guard as g; from pathlib import Path; root = Path('.'); n = g.needles(Path('churches.toml').read_text('utf-8-sig')); print('\n'.join(f.path for f in g.scan([p for p in g.tracked_files(root) if p != g.BASELINE_ENTRY], root, n)))"
```

Create `tests/fitness/leak_baseline.txt` with this header, followed by every path the command printed, one per line, in the order printed:

```text
# Tracked paths still allowed to name a church from churches.toml (extension spec 8.2).
# The leak-guard test fails when an entry here no longer names one, so this list can only
# shrink. M6 empties it and deletes this file. Never add a path to make a leak pass: fix
# the file instead.
```

The list should be close to this one. Investigate any path not on it before adding it: a new file that names a church is a leak to fix, not to baseline.

```text
README.md
docs/superpowers/plans/2026-10-01-sermon-crawler-m1.md
docs/superpowers/plans/2026-10-02-sermon-crawler-m2.md
docs/superpowers/plans/2026-10-15-sermon-crawler-m3.md
docs/superpowers/specs/2026-10-01-sermon-crawler-design.md
docs/superpowers/specs/2026-10-02-sermon-crawler-multi-church-design.md
tests/app/test_run_archive.py
tests/app/test_run_catalog.py
tests/app/test_run_downloads.py
tests/app/test_run_log.py
tests/app/test_summary.py
tests/archive/test_capture.py
tests/archive/test_freshness.py
tests/archive/test_wayback.py
tests/domain/test_positions.py
tests/domain/test_sermon.py
tests/factories.py
tests/fixtures/grace_fellowship/series_example_series_one.html
tests/fixtures/grace_fellowship/sermon_buzzsprout.html
tests/fixtures/grace_fellowship/sermon_s3.html
tests/fixtures/wayback/cdx_hit.txt
tests/fixtures/wayback/status_success.json
tests/fixtures/wayback/submit_job.json
tests/sources/site_fake.py
tests/sources/test_loud_html.py
tests/sources/test_loud_wordpress.py
tests/storage/test_catalog_cache.py
tests/storage/test_index_file.py
tests/storage/test_ledger.py
tests/storage/test_paths.py
tests/storage/test_tagger.py
tests/test_cli.py
tests/test_live.py
```

Run: `uv run pytest --no-testmon tests/fitness -q`
Expected: PASS, with `test_no_tracked_file_names_a_configured_church` now running, not skipped.

- [x] **Step 6: Add the pre-commit hook**

Append to the `local` repo's `hooks` list in `.pre-commit-config.yaml`:

```yaml
      - id: leak-guard
        name: leak guard (no church names in new tracked files)
        entry: uv run python scripts/leak_guard.py
        language: system
```

`pass_filenames` defaults to true, so the hook gets the staged files. Check that it catches a leak, then clean up:

```bash
printf 'Grace Fellowship\n' > leak-probe.md
git add leak-probe.md
uv run pre-commit run leak-guard --files leak-probe.md
git rm --cached -q leak-probe.md
rm leak-probe.md
```

Expected: the hook FAILS, printing `leak-probe.md: names grace fellowship`.

- [x] **Step 7: Run the gate**

Run the gate command.
Expected: PASS.

- [x] **Step 8: Commit**

```bash
git add scripts/leak_guard.py tests/fitness pyproject.toml .pre-commit-config.yaml
git commit -m "feat: add the leak guard with a shrinking baseline and a pre-commit hook"
```

The commit runs the new hook on the staged files. The new files name only the invented church, and the baseline file is exempt, so the hook passes.

> **As built (`4718edd`):** diverged — the test module registers itself in sys.modules before exec_module; reason: @dataclass with `from __future__ import annotations` crashes collection on Python 3.12 otherwise.

---

### Task 9: User docs and the manual checklist

The README is rewritten for a public audience in M6. M3 only makes it accurate: churches come from `churches.toml` or `sermons add`, the index has a `format` column, and the leak guard exists. Its examples switch to the invented church, so `README.md` stops naming a real one and leaves the leak baseline. The baseline shrinking is the ratchet at work.

**Files:**

- Modify: `README.md`, `docs/manual-checklist.md`, `tests/fitness/leak_baseline.txt`

**Interfaces:**

- Consumes: the commands and files built in Tasks 1–7, and Task 8's `tests/fitness/leak_baseline.txt` (Step 2 edits it).
- Produces: nothing the code uses. The version bump is not part of this plan (see the end of Step 5).

- [x] **Step 1: Update the README**

In `README.md`:

1. In the first paragraph, replace the last sentence ("The design is in [the spec](...).") with: `The design is in [the spec](docs/superpowers/specs/2026-10-01-sermon-crawler-design.md) and [its multi-church extension](docs/superpowers/specs/2026-10-02-sermon-crawler-multi-church-design.md).`

2. Replace the `## Setup` section, up to `## Use`, with:

   ````markdown
   ## Setup

   ```bash
   uv sync
   ```

   Then tell sermon-crawler which churches to read. Either let it recognize a church's website:

   ```bash
   uv run sermons add https://grace.example.org
   ```

   or copy `churches.example.toml` to `churches.toml` and uncomment an example. `churches.toml`
   is yours: git ignores it.

   - `sermons add` recognizes WordPress sites that run the Loud sermons plugin. It prints the
     entry before writing it; `--dry-run` prints it without writing, and `--slug` and `--name`
     replace the slug and name it proposes. It adds the entry at the end of the file and
     leaves your comments alone.
   - Keep a church's slug unchanged once you have downloaded from it. Its downloads and its
     cached catalog are keyed by slug, so a new slug starts its library over.
   - `--config PATH`, given before the command (`uv run sermons --config other.toml churches`),
     reads a different settings file.

   To archive with Internet Archive keys (strongly recommended; see [Archiving](#archiving)),
   copy `.env.example` to `.env` and fill in both keys.
   ````

3. In the `## Use` code block, replace every `grace-fellowship` with `grace`.

4. In the `--index` bullet, after the sentence "The index accumulates across runs.", add this sentence:

   ```markdown
   Its `format` column is the downloaded file's format (`mp3`), and is empty for a sermon not
   yet downloaded.
   ```

5. In `## Library layout`, replace `Grace Fellowship/            mp3s and index.csv` with `Grace Fellowship/        mp3s and index.csv`. Replace `state.db               what has been downloaded and archived` with `state.db               what has been downloaded and archived; an older layout`, followed by a new line `                           is upgraded on first use, and a newer one is refused`.

6. In `## Exit codes`, replace the rows for codes 1 and 2:

   ```markdown
   | 1 | Errors were logged; see the run's `errors.jsonl`. For `sermons add`: the site could not be reached or recognized, or the new entry was rejected and the file left as it was |
   | 2 | Bad arguments, conflicting flags, only one Internet Archive key set, a `--speaker`/`--series` that matches nothing, a missing or invalid `churches.toml`, an unknown `--church`, a `sermons add` slug already in use, or a `state.db` written by a newer version |
   ```

7. At the end of `## Development`, add:

   ```markdown
   **Leak guard.** With your own `churches.toml` in the repo root,
   `tests/fitness/test_no_church_leaks.py` and a pre-commit hook fail when a tracked file's
   path or content names one of your churches (its slug, name, or website host). Files that
   already did when the guard arrived are listed in `tests/fitness/leak_baseline.txt`. An entry
   that no longer names a church must be removed, so the list only shrinks. Without
   `churches.toml`, as in CI, the test skips.
   ```

Then check that the README names no real church:

Run: `grep -inE "grace" README.md`
Expected: no output.

- [x] **Step 2: Shrink the leak baseline**

Run: `uv run pytest --no-testmon tests/fitness/test_no_church_leaks.py -q`
Expected: FAIL. `report.stale == ["README.md"]`, because the README no longer names a church.

Delete the `README.md` line from `tests/fitness/leak_baseline.txt`, then run the same command again.
Expected: PASS.

- [x] **Step 3: Extend the manual checklist**

Append to `docs/manual-checklist.md`:

```markdown
- [x] Run `uv run sermons add <a Loud church's website> --dry-run`. Check that it says
      `loud-wordpress` and proposes a sensible slug (from the domain) and name (from the
      site), and that nothing was written.
- [x] Copy a library that M2 downloaded into, and run `fetch` on the copy with M3 for
      sermons it already holds. Check that nothing downloads again (the summary counts them
      as `skipped`), that `.state/state.db` still opens, and that an `--index` run keeps the
      old `index.csv` rows and adds a `format` column.
```

Change the checklist's opening sentence to `Run these after changing tagging, naming, indexing, archiving, shutdown, church config, or the state layout.`

- [x] **Step 4: Run the gate**

Run the gate command.
Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add README.md docs/manual-checklist.md tests/fitness/leak_baseline.txt
git commit -m "docs: document churches.toml and sermons add"
```

This plan sets no version. M3 completes a milestone, so once the final review is clean, a separate `build: set version to 0.3.0 (M3 landed)` commit bumps `__version__` and `uv lock`, and is tagged, as `f97f0fc` did for M2.

> **As built (`dce0cac`):** matches plan.

---

## Spec coverage

| Ext spec requirement (M3) | Task |
|---|---|
| §3.1 string ids; Loud ids as decimal digits | 1 |
| §3.1 optional series (position and size `None`), optional `published` | 2 |
| §3.1 ordering `(date, published, natural(id))`, `None` last; pinned against Loud | 1, 2 (Decision 7) |
| §3.2 `filename(sermon, fmt, dir_len)`; no-series field omitted; real extension counted | 2 |
| §3.3 `AudioFormat` enum in `domain/` | 2 |
| §3.4 en and em dashes normalized; `raw` kept | 2 (tests only, Decision 6) |
| §3.5 `user_version`, one-transaction 0→1 migration, E54, cache schema bump, index `format` | 3 (cache bump in 2) |
| §4.1 `churches.toml`, `--config`, whole-file validation before network, `churches.example.toml` | 5 |
| §4.2 adapter registry; `Church` gains adapter and options | 4, 5 (Decisions 1–3) |
| §4.3 `sermons add` with Loud detection, slug and name proposal, `--dry-run`, append and rollback | 6 |
| §4.4 `--church` against the config (E38); `sermons churches` with adapters | 5 |
| §5 adapters never import each other (import-linter) | 4 |
| §7 E36–E42, E54, one test per row | 3, 5, 6, 7 |
| §8.2 leak guard: needles, path and content, skip without config, hook, shrinking baseline | 8, 9 |
| §9 M3 testing: domain, config, `add`, migration, fitness | 1–8 |

## Divergence index

<!-- generated by plan_map.py --write-index; do not edit -->

| Task | SHA | Divergence |
|---|---|---|
| 2 | `f30a9c7` | the two test_bible.py dash tests use –/— escapes instead of literal dashes; reason: ruff RUF001 rejects the literal en dash. |
| 3 | `10898ac` | _in_one_transaction resets db.isolation_level to "DEFERRED" instead of ""; reason: "" fails strict mypy and the two are equivalent. Also added a non-numeric text-id round-trip test (ledger minor from Task 1 review). |
| 6 | `9df2ada` | test_add.py annotates the parametrized `fields` as dict[str, Any] instead of dict[str, str]; reason: mypy strict rejects the **fields splat otherwise. |
| 8 | `4718edd` | the test module registers itself in sys.modules before exec_module; reason: @dataclass with `from __future__ import annotations` crashes collection on Python 3.12 otherwise. |

## Resume State

- Last completed task: Task 9: User docs and the manual checklist
- Commit SHA: 5af38a6
- Checkboxes: 85/85 ticked
- Next task: none (plan complete)
- Known-failing tests / caveats: Plan complete (Tasks 1-9). Released as version 0.3.0: the commit tagged v0.3.0, published as a single commit without the development history. The deferred minors (natural_key int() on >4300-digit runs; ledger ROLLBACK guard; normalize_url non-numeric port; E42 restore failure unreported; dry-run slug-taken; leak_guard UnicodeDecodeError) were fixed in 4869271..bb4f20f. Still open: commit-gate cold-cache timeout / hypothesis deadline flake (see .superpowers/sdd/2026-10-15-sermon-crawler-m3/progress.md).
