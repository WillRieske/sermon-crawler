# Sermon Crawler — Design Spec

**Date:** 2026-10-01
**Status:** implemented in M1 and M2; extended through M3 (v0.3.0) by the multi-church spec

## Summary

`sermon-crawler` is a command-line tool that downloads a church's sermon recordings as neatly
named, fully tagged mp3 files, and saves every sermon page, mp3, and series page to the
Internet Archive's Wayback Machine. The first supported church is Grace Fellowship
(<https://grace.example.org/sermons/>, several hundred sermons); the domain
logic is church-agnostic so other churches can be added.

A run picks sermons with filters (date range, speaker, series, Bible book), then for each one:
downloads the mp3 under a name like

```text
2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21 - Example Sermon Thirty Six.mp3
```

writes the sermon's metadata into the file's ID3 tags, and asks the Wayback Machine to save the
sermon page and mp3 if it has not already. Failures never stop a run; they are written to an
error log and the run continues. Notable non-failures (a sermon with no audio, an unparseable
passage) go to a warning log.

With `--index`, a run downloads nothing and instead builds a CSV table of contents of the
matched sermons with all their metadata, still archiving unless `--no-archive` is given.
With `--archive-only`, a run only archives.

## Glossary

| Term | Meaning |
|---|---|
| **Church** | A congregation whose sermons are crawled. Has a `slug` (`grace-fellowship`), a display `name` (`Grace Fellowship`), and a `base_url`. |
| **Sermon** | One preached message: title, sermon date, series, position, speaker, passages, page URL. |
| **Sermon key** | `(church slug, site sermon id)`. Site ids are only unique within one church's site. |
| **Sermon date** | The date the sermon was preached, as displayed on the site (`September 28, 2025`). Not the WordPress publish date, which is usually a day or more later. |
| **Series** | A named group of sermons (`Example Series One`). Every Grace Fellowship sermon has exactly one. |
| **Position** | A sermon's 1-based rank within its series, ordered by sermon date. |
| **Speaker** | The person preaching. At most one per sermon; may be absent. |
| **Book** | One of the 66 canonical Bible books, with an alias table (`1 Cor.`, `1Cor`, `I Corinthians`). |
| **Passage** | A Scripture reference attached to a sermon. Keeps the site's `raw` text plus a parsed `book` and normalized `reference`. A sermon has zero or more. |
| **Catalog** | The complete list of a church's sermons with all fields resolved, cached locally. |
| **Source** | An adapter that builds a church's catalog and resolves a sermon's mp3 URL (the `SermonSource` protocol). |
| **Library** | The output directory: one folder per church holding the tagged mp3s, plus the `.state/` folder. |
| **Snapshot** | One Wayback Machine capture of a URL. |
| **Fresh** (series page) | The newest snapshot of a series page lists the same set of sermon URLs as the live page. |
| **Error log** | A per-run JSON Lines file recording every failure the run recovered from. Any entry makes the exit code 1. Conditions are catalogued as rows E1–E35 in §6. |
| **Warning log** | A per-run JSON Lines file recording notable conditions that are not failures (no audio, unparsed passage, date fallback, truncated title, and the others in §6). Never affects the exit code. |
| **Index** | A CSV table of contents of sermons and their metadata, built by `--index` runs and accumulated across runs. |

## 1. Scope

In scope:

- Crawling sites that use the "Loud" WordPress sermons plugin (Grace Fellowship today), via one
  configurable adapter.
- Filtering, downloading, tagging, renaming, and Wayback archiving as described below.

Out of scope (YAGNI):

- Video (sermons also have YouTube embeds; they are ignored).
- Cover art, transcripts, sermon descriptions.
- Archiving the general `/sermons/` listing pages, speaker pages, or passage pages. These
  re-paginate constantly and add nothing that the series and sermon pages do not.
- A plugin-loading system for sources. Churches are a dict in code.

## 2. Site findings (Grace Fellowship, 2026-10-01)

These facts drive the design and are captured in test fixtures.

- **WordPress REST API** at `/wp-json/wp/v2/`:
  - `loud_sermon` (paginated, `per_page` up to 100, `X-WP-Total` and `X-WP-TotalPages` headers; when a proxy strips `X-WP-TotalPages`, paging goes on until a short or empty page, or HTTP 400 past the end) gives `id`, `slug`,
    `link`, `title.rendered` (HTML-escaped), publish `date`, and term-id lists
    `loud_sermon_series`, `loud_sermon_speaker`, `loud_sermon_passage`.
  - `loud_sermon_series`, `loud_sermon_speaker`, `loud_sermon_passage` give id → `name`, `slug`.
  - The API exposes **neither the sermon date nor the mp3 URL** (`acf` is empty).
- **Series pages** (`/sermons/series/<slug>/`) list every sermon in the series on one page, with
  no pagination, even for the largest series. Each item is a
  `.loud_sermons_item_title` block containing `.loud_sermons_item_date` (`September 28, 2025`)
  and an `h3 a` linking to the sermon page. The date follows the site's WordPress date format;
  the parser reads `F j, Y`, `Y-m-d`, `M j, Y`, `j F Y` and `j M Y`, and never guesses
  a day-first or month-first numeric date such as `03/04/2025` (it counts as unreadable, so
  E11 applies). Relative and protocol-relative links resolve against the page URL.
- **Sermon pages** (`/sermons/<slug>/`) contain the mp3 in
  `<audio class="wp-audio-shortcode"><source type="audio/mpeg" src="…mp3?_=1">`. The
  `?type=listen` query is not needed. The page also shows the date in `.loud_sermon_date`.
- **mp3 hosts:** recent sermons on Buzzsprout (`www.buzzsprout.com/…/episodes/….mp3`), older
  ones on S3 (`example-bucket-one.s3.us-east-1.amazonaws.com/audio/…`).
- **Data shape:** every sermon has exactly 1 series; a few have no speaker or no
  passage, or have two passages.
- **Messy passage text** exists: stray spaces around the colon, and chapter ranges
  without verses.

## 3. Domain model (pure core)

`src/sermon_crawler/domain/` uses only the standard library (frozen dataclasses, enums,
`datetime.date`). No I/O, no HTTP, no pydantic.

- `Church(slug: str, name: str, base_url: str)`
- `Series(id: int, name: str, slug: str, url: str)`
- `Speaker(id: int, name: str, slug: str)`
- `Book`: enum of the 66 books, each with a canonical name and aliases. Lookup is
  case-insensitive and ignores periods and internal whitespace (`1 cor.` = `1Cor` = `1 Corinthians`).
  Roman-numeral prefixes (`I`, `II`, `III`) are accepted as aliases.
- `Passage(raw: str, book: Book | None, reference: str)`
  - Parsing: collapse whitespace around `:` and `-`, then match the longest book alias at the
    start, then take the remainder as `reference` (`12:35-48`; may be empty for a book-only
    passage).
  - If no book matches, `book=None` and `reference` is the cleaned raw text. This is written
    to the warning log (`passage_unparsed`, §6), not the error log.
  - Parsing is idempotent: parsing a passage's own rendered form yields the same passage.
- `Sermon(church, id, slug, title, date, published: datetime, series, position,
  speaker: Speaker | None, passages: tuple[Passage, ...], page_url)`
  - `published` is the WordPress publish datetime, used only to break position ties.
  - `key` property returns the sermon key.

### 3.1 Positions

`assign_positions(sermons)` groups by series, sorts each group by
`(sermon date, publish datetime, id)`, and numbers from 1. Positions are computed over the
**whole** series, never over a filtered subset, so a sermon's number never depends on the
filters used.

### 3.2 Filenames

`filename(sermon) -> str` is a pure function producing:

```text
{date} - {series} {position:02} - {speaker} - {passages} - {title}.mp3
```

- `date` is ISO (`2025-09-28`).
- `passages` renders each passage as `{book canonical name} {reference}` with `:` replaced by
  `.` (`1 Corinthians 1.1-2`), joined with `, `. An unparsed passage renders its cleaned raw
  text with `:` replaced by `.`.
- Field sanitization, applied to each field before joining:
  - A literal ` - ` inside a field becomes ` – ` (en dash), so ` - ` only ever appears as the
    delimiter.
  - Windows-illegal characters `<>:"/\|?*` and control characters are removed (after the
    passage `:` → `.` substitution).
  - Leading/trailing whitespace and hyphens, and trailing dots, are stripped. Without this a
    field ending in ` -` would join to ` - - `.
  - Runs of internal whitespace collapse to one space.
- **Empty fields are omitted**, along with their delimiter. A field that is empty after
  sanitization (a missing speaker, no passages, or a field reduced to nothing) is dropped
  before joining, so a sermon with no passage is named
  `2019-04-21 - Easter 01 - Example Pastor F - Example Sermon Forty Two.mp3`, never `… - Example Pastor F -  - …`.
  The filename therefore never contains a doubled space, a doubled delimiter, or a leading or
  trailing delimiter. The trade-off: a name's field positions are not fixed, so tools must read
  the ID3 tags, not parse the filename, to tell which field is missing.
- The whole path must fit within Windows' `MAX_PATH` of 260, which counts the terminating
  NUL, so at most 259 characters. `filename` takes the target directory length
  as a parameter and truncates **only the title** (at a word boundary when possible) to fit.
  If even an empty title does not fit, it raises `FilenameTooLong`.

### 3.3 Filters

`SermonFilter` holds optional criteria; `matches(sermon) -> bool`.

| Flag | Semantics |
|---|---|
| `--from DATE`, `--to DATE` | Inclusive bounds on sermon date (`YYYY-MM-DD`). |
| `--speaker TEXT` (repeatable) | Case-insensitive substring of speaker name or slug. A sermon with no speaker never matches. |
| `--series TEXT` (repeatable) | Case-insensitive substring of series name or slug. `genesis` matches every series containing "genesis". |
| `--book NAME` (repeatable) | Resolved through the `Book` alias table **when the CLI parses arguments**. An unknown book is a usage error (exit 2). Matches if any of the sermon's passages is in that book. |

Different flags combine with AND; repeats of one flag combine with OR. No flags matches every
sermon.

The CLI trims spaces and tabs from each `--speaker` and `--series` value. A value that is blank
after trimming is a usage error (exit 2), since an empty substring would match every name.
`SermonFilter` itself rejects a blank or untrimmed term.

## 4. Components

```text
src/sermon_crawler/
  domain/     church, sermon, bible (Book, Passage), positions, naming, filters   [pure]
  sources/    protocol.py (SermonSource), loud_html.py, loud_api.py, loud_wordpress.py,
              churches.py
  archive/    wayback.py (CDX lookup, SPN2 submit/poll, snapshot fetch), freshness.py
  storage/    paths.py, atomic.py, catalog_cache.py, ledger.py (SQLite), downloader.py,
              tagger.py, index_file.py
  app/        run.py (orchestration), context.py, catalog.py, resolve.py, downloads.py,
              indexing.py, run_log.py (error + warning logs), lock.py, summary.py
  clock.py    Clock protocol + SystemClock (injected so tests never sleep)
  http.py     request_with_retry (§6 retry rules)
  issues.py   IssueLog protocol: how adapters report errors and warnings
  config.py   every limit and timing constant
  cli.py
```

Layer rules, enforced by import-linter contracts:

- `domain` imports nothing from the other packages, and no third-party package.
- `sources`, `archive`, `storage` may import `domain` and the shared top-level modules
  (`clock`, `http`, `issues`, `config`), never `app` or `cli`.
- `app` may import all of the above; `cli` imports `app` and `domain`.

### 4.1 `SermonSource` protocol

```python
class SermonSource(Protocol):
    church: Church
    async def build_catalog(self, log: IssueLog) -> CatalogBuild: ...  # (sermons, complete)
    async def resolve_audio_url(self, sermon: Sermon) -> str: ...
    async def series_listing(self, series: Series) -> frozenset[str]: ...  # live sermon URLs
    def parse_series_listing(self, html: str) -> frozenset[str]: ...       # for snapshots
```

`resolve_audio_url` raises `NoAudio` when the page has no `<audio>` source. `build_catalog`
raises `CatalogUnavailable` when the REST API itself fails (§6, E8); `CatalogBuild.complete`
is false when any sermon was excluded (E9, E12).

### 4.2 `LoudWordPressSource`

Configured by a `Church`. Builds the catalog by:

1. Fetching all `loud_sermon` pages (`per_page=100`, `_fields` limited to what is used) and the
   three taxonomy endpoints. Responses are validated with pydantic models at this boundary.
2. Fetching every series page and mapping sermon URL → sermon date.
3. For a sermon missing from its series page, falling back to its own page's
   `.loud_sermon_date` (§6, E11). If that also fails, the sermon is excluded and an error is
   logged (E12).
4. Unescaping HTML entities in titles and names (`&#8211;` → `–`).
5. Assigning positions (§3.1).

`churches.py` holds `CHURCHES: dict[str, Church]`, initially `{"grace-fellowship": Church(...)}`,
and a factory returning the source for a church slug.

### 4.3 Library layout and state

```text
<out>/                      default ./sermons, set with --out
  Grace Fellowship/
    2025-09-28 - Example Series One 07 - Example Pastor E - John 3.16-21 - Example Sermon Thirty Six.mp3
    index.csv               written by --index runs (§5.1)
  .state/
    lock                    <pid>:<start time> of the running process, if any
    catalog/grace-fellowship.json
    state.db
    runs/2026-10-01T14-03-22/
      errors.jsonl          created only if the run logs an error
      warnings.jsonl        created only if the run logs a warning
```

State lives inside the library because deduplication is about what this library holds.

`state.db` (SQLite) tables:

- `downloads(church, sermon_id, filename, audio_url, downloaded_at)`
- `archived_urls(url, status, snapshot_timestamp, checked_at)`, where `status` is `archived`
  (snapshot confirmed), `submitted` (submitted but not yet confirmed), or `failed`. Only
  `archived` is final; the other two are re-checked by the next run.

The catalog cache records a `schema_version`, `built_at`, and `complete` flag (§5 step 1).

### 4.4 Tagging

ID3v2.3 (for Windows Explorer compatibility) via mutagen:

| Frame | Value |
|---|---|
| `TIT2` title | Sermon title |
| `TPE1` artist | Speaker name (omitted if none) |
| `TPE2` album artist | Church name (`Grace Fellowship`) |
| `TPUB` publisher | Church name |
| `TALB` album | Series name |
| `TRCK` track | `position/series size` (`7/12`) |
| `TDRC` date | Sermon date |
| `TCON` genre | `Sermon` |
| `TXXX:Scripture` | Raw passage texts joined with `; ` (omitted if none) |
| `WOAS` source URL | Sermon page URL |

## 5. Data flow of `sermons fetch`

```bash
sermons fetch --church grace-fellowship [filters] [--out DIR] [--refresh] [--dry-run]
              [--index | --archive-only] [--no-archive]
sermons churches
```

`--church` is required. `sermons churches` lists configured churches.

| Flags | Download | Index | Archive |
|---|---|---|---|
| (none) | yes | no | yes |
| `--no-archive` | yes | no | no |
| `--index` | no | yes | yes |
| `--index --no-archive` | no | yes | no |
| `--archive-only` | no | no | yes |
| `--dry-run` (with any of the above) | no | no | no; prints target filenames only |

`--index` with `--archive-only`, and `--archive-only` with `--no-archive` (nothing to do), are
usage errors (exit 2).

0. **Start.** Validate arguments and credentials (§5.3); a problem is a usage error (exit 2).
   Take the library lock `.state/lock`, which holds the run's PID and that process's start
   time as `<pid>:<start time>` (just `<pid>` when the start time can't be read). The lock is
   held only if that PID is alive and, when both start times are known, the live process
   started at the recorded time. So a PID that Windows has reused for another process does
   not hold it. A held lock exits 3. Any other lock (dead PID, reused PID, corrupt
   content) is stale and is taken over with a `stale_lock` warning.
   Create the run folder `.state/runs/<run start>/`. Delete leftover `*.part` files from an
   interrupted run, with a `stale_part_removed` warning each.
1. **Catalog.** Use `.state/catalog/<church>.json` only if all of these hold: it is younger
   than 12 hours, `--refresh` is absent, its schema version matches, and it is marked
   `complete`. Otherwise rebuild it (§4.2) and rewrite it atomically.
   - A rebuild that logged any error is written with `complete: false`, so the next run
     rebuilds rather than trusting a partial catalog for 12 hours.
   - A cache that cannot be read or parsed is ignored (warning `catalog_cache_invalid`).
   - If the REST API fails during a rebuild and any cache exists, even a stale or incomplete
     one, the run uses it (warning `catalog_stale`). With no cache at all, the run aborts
     (exit 3).
2. **Filter.** A `--speaker` or `--series` value that matches no speaker or series in the
   catalog is a usage error (exit 2) that lists the valid names, because a typo would
   otherwise look like an empty result. A filter that matches zero sermons for any other
   reason (such as a date range) is not an error. Print the matched series, speakers, and
   sermon count. With `--dry-run`, print each target filename and stop; the exit code still
   follows §6, so catalog errors still give exit 1.
3. **Resolve.** For each matched sermon, fetch its page and extract the mp3 URL, stripping the
   `?_=1` query. The outcome is `ok`, `no_audio`, or `error`. A `no_audio` sermon is a
   **normal skip**, not an error: it is counted in the summary and written to the warning log,
   and its page is still archived and indexed.
4. **Download** (default mode only), for each sermon resolved `ok`:
   - If `downloads` has the sermon and the file exists under the current computed name: skip.
   - If `downloads` has it under a different name and that file exists: rename it to the new
     name and retag it.
   - If the target file exists but is not in `downloads` (for example, lost state): adopt it
     into `downloads` and retag it.
   - Otherwise stream the mp3 in 64 KB chunks to `<name>.part`, check it (Content-Type is
     `audio/*`, `application/octet-stream`, or `binary/octet-stream`, which S3 serves for
     untyped objects; bytes received equal `Content-Length` when that
     header is present), tag it, rename it to `<name>`, and record it in `downloads`.
   - Never overwrite: if a rename or download target is already occupied by a different
     sermon's file, or two matched sermons compute the same filename, log
     `filename_collision` and leave both files untouched.
5. **Index** (`--index` mode only): update the index (§5.1) with every matched sermon,
   whatever its resolve outcome.
6. **Archive** (unless `--no-archive`), concurrently with steps 4 and 5 on its own queue. The
   URLs are deduplicated within the run: each matched sermon's page URL (whatever its resolve
   outcome), each mp3 URL resolved `ok`, and each distinct series page among the matched
   sermons. The queue runs **pages first, mp3s last** (series pages, then sermon pages, then
   mp3s), so when the daily bandwidth cap (§5.4) is reached it defers only audio, never the
   small pages. Pacing and limits are in §5.4.
   - **Sermon page and mp3 URLs:** skip if `archived_urls` has status `archived`. A URL that
     is absent, `submitted`, or `failed` is looked up in CDX
     (`/cdx/search/cdx?url=<url>&filter=statuscode:[23]..&limit=-1`). If any snapshot exists,
     record `archived` and skip; otherwise submit to Save Page Now. If the CDX lookup itself
     fails, log an error and do **not** submit, since submitting blind could create the
     duplicate capture this step exists to prevent.
   - **Series pages:** find the newest snapshot via CDX, fetch it raw
     (`/web/<timestamp>id_/<url>`), and compare `parse_series_listing(snapshot)` with the live
     `series_listing`. Submit a new save only when there is no snapshot or the sets differ.
     Series pages are re-checked every run; the ledger records the result but never skips the
     check. Edge cases:
     - The live listing parses to an empty set: error, no save. The site's markup has probably
       changed, and the comparison would be meaningless.
     - The snapshot cannot be fetched: error, no save.
     - The snapshot parses to an empty set: treat it as out of date and save (warning
       `snapshot_unparseable`).
   - **Save Page Now:** with keys, `POST https://web.archive.org/save` with
     `Authorization: LOW <access>:<secret>` and form fields `url` and `skip_first_archive=1`
     (plus `force_get=1` for mp3s, which skips SPN2's HEAD-then-browser logic for plain
     files), then poll `/save/status/<job_id>`.
     - `success`: record `archived`.
     - `error`: record `failed` and log an error.
     - Still pending after 15 minutes (large mp3s are slow): record `submitted` with a
       `capture_pending` warning.
     - Without keys, submit anonymously and record `submitted`.
     - A later run re-checks every `submitted` and `failed` URL against CDX.
   - **Circuit breaker:** a daily account- or IP-level cap (§6, E27) stops archiving for the
     rest of the run. One error is logged; the remaining URLs are counted as "archive
     deferred" and are picked up by the next run. Per-URL and per-moment limits (E33–E35)
     do not trip the breaker.
7. **Summary.** Print counts (downloaded, renamed, adopted, skipped, indexed, no audio,
   archived, already archived, archive deferred, series fresh, series re-saved, warnings,
   errors), the SPN2 capture slots available at the end of the run (with keys), whether a
   daily cap was hit, and the paths of the index, warning log, and error log when they were written.
   Release the lock.

**Ctrl+C:** stop starting new work, cancel in-flight tasks, delete their `.part` files, flush
the logs, print the summary, release the lock, and exit 130. The ledger and the index only
ever hold completed work, so the next run resumes cleanly.

### 5.1 The index

`<out>/<church name>/index.csv`, one row per sermon, sorted by sermon date, then position,
then `sermon_id`.

- **Accumulates across runs.** An `--index` run reads the existing file, replaces the rows of
  the sermons it matched (keyed by `sermon_id`) with fresh data, keeps every other row, and
  rewrites the file atomically (temp file, then rename). Running `--index --book luke` and
  then `--index --book acts` leaves both books in the index. Delete the file to start over.
- **Encoding:** UTF-8 with BOM (`utf-8-sig`), so Excel displays `–` and accented names
  correctly. Standard CSV quoting.
- **Multi-valued fields** (passages, books) join with `; `.
- **A failed resolve never erases good data.** If a matched sermon's resolve fails and the
  index already has a row for it, that row is kept unchanged (the error is still logged).
  Without an existing row, a new row is written with `audio_status` `error`.
- If the existing file cannot be read as an index, or cannot be replaced, the run writes
  `index.<run start>.csv` beside it instead (§6, E22 and E23), so the run's work is not lost.

| Column | Example |
|---|---|
| `sermon_id` | `10002` |
| `church` | `Grace Fellowship` |
| `date` | `2025-09-28` |
| `series` | `Example Series One` |
| `position` | `7` |
| `series_size` | `7` |
| `speaker` | `Example Pastor E` (empty if none) |
| `title` | `Example Sermon Thirty Six` |
| `scripture` | `John 3:16-21` (normalized: canonical book name, cleaned spacing) |
| `scripture_raw` | `John 3:16-21` (as shown on the site) |
| `books` | `John` |
| `filename` | The name the mp3 has or would have in the library |
| `page_url` | `https://grace.example.org/sermons/example-sermon-thirty-six/` |
| `audio_url` | The mp3 URL (empty if no audio or resolve failed) |
| `audio_status` | `ok`, `no_audio`, or `error` |
| `indexed_at` | ISO timestamp of the run that wrote the row |

### 5.2 Concurrency and politeness

- One shared `httpx.AsyncClient` per host family with a descriptive User-Agent
  (`sermon-crawler/<version> (+contact URL)`).
- The church site: at most 3 concurrent requests.
- mp3 downloads: at most 3 concurrent.
- Wayback: see §5.4.
- All limits are constants in one config module.

### 5.3 Credentials

`IA_ACCESS_KEY` and `IA_SECRET_KEY` are read from the environment, or from a `.env` file in the
working directory (python-dotenv). Both present means authenticated; neither means
anonymous; exactly one present is a usage error (§6, E1). Keys are never logged. `.env` is
gitignored and `.env.example` documents the names.

### 5.4 Wayback limits and pacing

Source: the SPN2 public API doc (Google Doc "Save Page Now 2 Public API Docs",
`https://docs.google.com/document/d/1Nsv52MvSjbLb2PCpHlat0gkzw0EvtSgpKHu4mk0MnrA`, revision of
2026-07-22), verified 2026-10-01. Limits change, so every number below is a config constant.

| Limit | With keys | Anonymous |
|---|---|---|
| Captures per minute | 7 | 3 |
| Captures per day | 30,000 | 200 |
| Bandwidth per day | 5 GB | 500 MB or 2 GB (the doc contradicts itself) |
| Captures of one URL per day, by anyone | 5 or 10 (the doc contradicts itself) | same |
| Concurrent capture sessions | not stated; read from the user-status endpoint | not stated |

- **User status:** `GET https://web.archive.org/save/status/user?_t=<random>` (keys required)
  returns `{"available": N, "processing": M}`. With keys, the archive queue reads it at the
  start of the run and before each submit, and runs at most `min(3, available)` jobs at once.
  When `available` is 0, it waits and polls again instead of submitting into a certain
  `error:user-session-limit`.
- **Rate:** submissions are spaced to stay under the per-minute limit: at most 6 per minute
  with keys and 2 per minute without, leaving headroom.
- **What this means for the backfill:** the binding limit is **bandwidth**, because several
  hundred mp3s total roughly 20–30 GB.
  - With keys, the several hundred page captures finish in the first run (under 2 hours at 6 per
    minute), and the mp3 captures take about **4–6 daily runs** at 5 GB per day.
  - Anonymous, 200 captures and at most 2 GB per day stretch the backfill to **weeks**.
    Keys are strongly recommended.
  - After the backfill, a weekly run captures 2–3 URLs and never approaches a limit.
- **Rotating accounts or IP addresses to evade these limits is out of scope.** The design
  handles the limits by pacing and by resuming on the next run.

## 6. Error handling

**Principle:** a per-item failure is logged and the run moves on. Only the conditions marked
*abort* stop work, and each of those still prints the summary and releases the lock.

**Logs.** Each run writes to `.state/runs/<run start>/`:

- `errors.jsonl`: failures. Any line makes the exit code 1.
- `warnings.jsonl`: notable conditions that are not failures. These never affect the exit
  code.
- Both share one line shape: `timestamp`, `church`, `sermon_id` (when applicable), `stage`,
  `url`, `kind` (exception type for errors, warning name for warnings), `message`. Each file is
  created only when its first line is written.
- Console logging uses structlog key/value events at the infrastructure boundaries (HTTP
  requests, Wayback jobs, file writes) on stderr. The two files are the durable record of a
  run; the console is not.

**Retries** apply only to transient failures: timeouts, connection errors, HTTP 5xx, and 429.
There are 3 attempts with exponential backoff (base 2 s), honoring `Retry-After`. Everything
else (404, other 4xx, parse and validation failures, file errors) fails on the first attempt.
Retry delays, poll intervals, and timeouts read an injected clock, so tests never sleep.

| # | Condition | Behavior | Log |
|---|---|---|---|
| E1 | Bad arguments, unknown church or book, malformed or inverted dates, blank `--speaker`/`--series` value, conflicting flags, exactly one IA key | Exit 2 before any network call | console |
| E2 | `--speaker`/`--series` value matches nothing in the catalog | Exit 2, list valid names | console |
| E3 | Library lock held by a live process with the recorded start time | Exit 3 | console |
| E4 | Stale lock: its PID is dead, reused by a process with a different start time, or corrupt | Take it over | warning `stale_lock` |
| E5 | Leftover `.part` files at start | Delete them | warning `stale_part_removed` |
| E6 | Catalog cache unreadable or wrong schema version | Ignore it and rebuild | warning `catalog_cache_invalid` |
| E7 | REST API failure or pydantic validation failure during rebuild, some cache exists | Use the cache | warning `catalog_stale` |
| E8 | REST API failure or pydantic validation failure, no cache | *Abort*, exit 3 | error |
| E9 | Sermon references an unknown series/speaker/passage term id, or has no series | Exclude the sermon; catalog marked incomplete | error |
| E10 | Sermon has more than one series or speaker | Use the first one the API lists | warning `multiple_terms` |
| E11 | Series page fails, a sermon is missing from it, or its listed date is unreadable (the message names the date text) | Fall back to the sermon page's date | warning `date_fallback` |
| E12 | Fallback date also fails (fetch error or unparseable date) | Exclude the sermon; catalog marked incomplete | error |
| E13 | Passage text matches no book | Keep it unparsed (§3) | warning `passage_unparsed` |
| E14 | Sermon page has no `<audio>` source | Skip download; still index and archive the page | warning `no_audio` |
| E15 | Sermon page fetch fails during resolve | Skip download; index as `error` (§5.1); still archive the page URL | error |
| E16 | mp3 download fails, or fails its Content-Type/length check | Delete `.part`; retried next run | error |
| E17 | Tagging or retagging fails (including a file locked by a media player) | Delete `.part` if new; leave an existing file untouched | error |
| E18 | Rename or download target occupied by a different sermon, or two sermons compute one filename | Touch neither file | error `filename_collision` |
| E19 | Title shortened to fit the path limit | Continue | warning `title_truncated` |
| E20 | `FilenameTooLong` (even an empty title does not fit) | Skip download | error |
| E21 | Disk full | *Abort the download queue only*; index and archive continue | error (logged once) |
| E22 | Index file unreadable or has unexpected columns (e.g. resaved from Excel) | Leave it; write `index.<run start>.csv` beside it | error |
| E23 | Index file cannot be replaced (open in Excel, which locks it on Windows) | Write `index.<run start>.csv` beside it | error |
| E24 | CDX lookup fails | Do not submit that URL | error |
| E25 | SPN2 job ends in `error`, or anonymous submit gets a non-2xx | Record `failed`; re-checked next run | error |
| E26 | SPN2 job still pending after 15 minutes | Record `submitted`; re-checked next run | warning `capture_pending` |
| E27 | Daily cap: `error:max-daily-bandwidth`, `error:max-daily-bandwidth-from-ip`, `error:max-daily-bandwidth-host`, an account daily-capture cap, or HTTP 429 from SPN2 itself after retries | *Abort the archive queue only*; rest counted as deferred | error (logged once) |
| E28 | Live series listing parses to an empty set | No save | error |
| E29 | Series snapshot cannot be fetched | No save | error |
| E30 | Series snapshot parses to an empty set | Treat as out of date; save | warning `snapshot_unparseable` |
| E31 | Ctrl+C | Clean shutdown (§5), exit 130 | console |
| E32 | Unexpected exception inside one item's task | Log it with traceback; continue with other items | error |
| E33 | `error:user-session-limit`, or user status reports `available: 0` | Wait for a free slot, then submit; not a failure | console |
| E34 | `error:too-many-requests` (the *target* host is rate-limiting Wayback) | Wait 20 s and resubmit, counting as a retry attempt; after the last attempt, record `failed` | error only when attempts run out |
| E35 | `error:too-many-daily-captures` (the URL hit its per-URL daily cap, so it was captured today) | Record `failed`; the next run's CDX check finds today's captures and records `archived` | warning `url_capture_cap` |

**Exit codes:** 0 when the error log is empty (warnings never count), 1 when any error was
logged, 2 for usage errors (E1, E2), 3 when the run could not start or could not get a
catalog (E3, E8), and 130 on Ctrl+C. The exit code is decided after the run finishes; it
never stops a run early.

## 7. Memory and disk

- Peak RAM stays roughly flat at 50–70 MB regardless of how many sermons are fetched. The catalog
  is under 1 MB, HTML pages are parsed one at a time, and mp3s are streamed in 64 KB chunks and
  never held whole.
- Wayback fetches mp3s itself; the tool sends only URLs. Wayback's own 5 GB/day bandwidth cap
  is what paces the mp3 archiving backfill (§5.4).
- Disk is the real cost: a full backfill is roughly 20–30 GB of audio.

## 8. Testing and gates

- **TDD on `domain/`:** passage parsing (including every messy example in §2), book aliases,
  positions, filters, and filenames (including truncation at a word boundary and
  `FilenameTooLong`).
- **Hypothesis property tests:**
  - Every generated filename contains no Windows-illegal characters and fits the path limit.
  - For any field values, `filename.split(" - ")` yields exactly the non-empty sanitized fields,
    in order. No name contains `  `, ` -  - `, or starts or ends with a delimiter.
  - Every alias of every book parses to that book; passage parsing is idempotent.
  - Positions number each series 1..n with no gaps, independent of input order.
  - Filters: an empty filter matches everything; AND across flags; OR within a flag.
  - Index round trip: writing rows and reading them back yields the same rows, for any field
    text (commas, quotes, newlines, non-ASCII).
- **Adapter tests** use committed fixtures and `httpx.MockTransport`; the unit suite makes no
  network calls.
  - Fixtures: API JSON pages, taxonomy responses, a series page, a Buzzsprout-era sermon page,
    an S3-era sermon page, a page with no audio, CDX responses (hit, miss), SPN2 submit and
    status responses (success, error, pending, each E27/E33–E35 error string), user-status
    responses (slots free, none free), and series snapshots (matching,
    differing, unparseable).
  - Extractors: dates, sermon URLs, and mp3 URLs pulled from each fixture, including `?_=1`
    stripping and HTML-entity unescaping.
  - Tagger: tags written to a small fixture mp3 read back correctly with mutagen as ID3v2.3,
    with absent speaker and passages omitting their frames.
  - Retry: 5xx and 429 retried up to 3 attempts; `Retry-After` honored; 404 not retried.
- **Error-handling tests:** one test per row E1–E35 in §6, named after the row (for example,
  `test_e24_cdx_failure_does_not_submit`). Each asserts the row's behavior, its log entry (or
  the absence of one), and the resulting exit code. The rows are the checklist; a row without
  a test is a gap.
- **Run-level tests** (fake source, fake Wayback, temp library, injected clock):
  - the mode table in §5: each flag combination downloads, indexes, and archives exactly what
    the table says, and the two invalid combinations exit 2;
  - re-run idempotence: a second identical run downloads nothing, submits nothing, and rewrites
    the index with identical rows apart from `indexed_at`;
  - rename and retag on a title change, and adoption of an untracked file;
  - catalog cache: a fresh complete cache is used; stale, `--refresh`, or incomplete triggers a
    rebuild;
  - archive URL deduplication: many sermons in one series yield one series-page check;
  - archive ordering and pacing: series pages, then sermon pages, then mp3s; submissions never
    exceed the per-minute rate or `available` slots (checked against the injected clock);
  - a bandwidth cap mid-run defers only the remaining mp3s when pages were queued first;
  - ledger statuses: `archived` is skipped without a CDX call; `submitted` and `failed` are
    re-checked;
  - series freshness: no snapshot, matching snapshot, and differing snapshot each give the
    right save decision;
  - log files exist only when non-empty.
- **Index tests:** column set and order, `utf-8-sig` encoding, `; ` joining, sort order,
  accumulation (a second run with a different filter keeps the first run's rows and replaces
  only re-matched ones), keeping an existing good row when resolve fails, and atomic rewrite
  (a failure mid-write leaves the old file intact).
- **One opt-in live smoke test** (pytest marker `live`, excluded from the gate): parse the
  live Example Series One series page, resolve one sermon's mp3 URL, and send a HEAD request to
  it. This proves the extractors still match the real site without the full
  catalog build. No download, no Wayback.
- **Fitness functions:** the import-linter contracts in §4.
- **Mutation testing** (pytest-gremlins) on `domain/` only, on demand.
  - **Milestone M2 designs the mutation-gate driver.** A bare `pytest --gremlins` puts every
    selected test node ID on one subprocess command line, and the parametrized `domain/`
    tests (books and aliases, passages, filenames) can exceed Windows' ~32K-character
    `CreateProcess` limit. M2 specifies a driver script, modelled on a sibling project's
    `scripts/mutation_gate_run.py` and `mutation_gate.sh`, that (a) chunks node IDs under the
    limit and merges per-chunk results, (b) runs one module per target with a pinned test
    subset, highest-value module first (`domain/filenames.py`, `domain/passages.py`), (c)
    collects failures instead of aborting on the first, and (d) records known survivors in
    a table. Design only in M2's plan if the limit is not yet hit; build it when it is.
- **Manual checklist** (`docs/manual-checklist.md`): play a tagged file and inspect its tags in
  a player and in Windows Explorer; open one Wayback snapshot of a sermon page, an mp3, and a
  series page; open `index.csv` in Excel and check that dashes and accents display; press
  Ctrl+C mid-download and check that no `.part` file or half-written index remains.

Toolchain, matching a sibling project: Python 3.12, uv, pinned versions. Dependencies: httpx,
pydantic, selectolax, mutagen, structlog, python-dotenv. Dev: pytest, pytest-xdist,
hypothesis, import-linter, ruff, mypy (strict, pydantic plugin), pre-commit, pytest-gremlins.
Gates: `.claude/gate.json` runs `ruff format --check`, `ruff check`, `mypy`, and
`pytest --no-testmon -n auto -m "not live"` (pytest-testmon is on by default for bare local runs, off for every trusted run); pre-commit, gitlint (conventional commits, a sibling project's
`.gitlint`), markdownlint-cli2; a GitHub Actions workflow runs the same gates.
