# Sermon Crawler — Multi-Church Extension Design Spec

**Date:** 2026-10-02
**Status:** implemented through M3 (v0.3.0); M4 plan not yet written
**Extends:** `2026-10-01-sermon-crawler-design.md` (the base spec). Section references like
"base §4.2" point there. Where this spec contradicts the base spec, this spec wins.

## Summary

Today the tool knows exactly one church, written into its code, and one kind of church website
(WordPress with the "Loud" sermons plugin). This extension makes it work for any church whose
site runs a supported platform, and prepares the project to be published on GitHub without
naming any real church.

What changes for the user:

- **Churches live in a local settings file**, `churches.toml`, that is never committed. The
  repo ships `churches.example.toml`.
- **`sermons add <url>`** looks at a church's website, recognizes its platform, and writes the
  settings entry for you.
- **Two new platforms:** Rock RMS sites (for example, Grace Fellowship 2) and any church with a
  **podcast feed** (the fallback when a site's platform is not recognized).
- **Recordings keep their real format** (mp3, wav, or m4a), named and tagged like today's mp3s.
  `--transcode-wav` optionally converts huge wav files to mp3 using ffmpeg.
- **A public repo** with a user-facing README, synthetic test data, a GPL-3.0-or-later
  license, and a guard that stops church names from being committed.

It is delivered in four milestones, M3–M6, after M2 (Wayback archiving, already specced in the
base spec):

| Milestone | Delivers |
|---|---|
| **M2** | Unchanged: Wayback archiving and the mutation-gate driver, as the base spec and M1 plan define them. |
| **M3** | Church config + adapter registry + `sermons add` (Loud detection only); domain changes (string ids, optional series, audio format) and the `state.db` migration; the leak guard (with a shrinking baseline). |
| **M4** | Rock RMS adapter and detector; audio format detection; wav and m4a tagging. Grace Fellowship 2 works end to end. |
| **M5** | Podcast RSS adapter and fallback detection; `--transcode-wav`. |
| **M6** | Public split: synthetic fixtures, README, license, CI, platform-neutral docs, empty leak baseline, fresh-history publish to GitHub. |

## Glossary

Terms from the base spec (Church, Sermon, Sermon key, Series, Position, Speaker, Passage,
Catalog, Source, Library, Error log, Warning log, Index) keep their meanings, except where
§3 changes a field's type.

| Term | Meaning |
|---|---|
| **Platform** | The software a church's website runs on: Loud WordPress, Rock RMS, or "has a podcast feed". |
| **Adapter** | The code that reads one platform. It provides a Source for a church, a Detector, and an Options model. Adapters ship with the tool; churches do not. |
| **Church config** | `churches.toml`: the user's local, uncommitted list of churches, each naming its adapter and adapter options. |
| **Detector** | An adapter's check that recognizes its platform from a church's homepage, and proposes a church config entry. |
| **Options model** | An adapter's pydantic model of its per-church settings (`[churches.<slug>.options]`). Validated when the config loads. |
| **Audio format** | `MP3`, `WAV`, or `M4A`, decided from the downloaded file's first bytes. Sets the file extension and how the file is tagged. |
| **Transcode** | Converting a downloaded wav to mp3 with ffmpeg (`--transcode-wav`). |
| **Local folder** | `local/`, gitignored: real-site captures (`local/fixtures/<slug>/`) and church-specific notes (`local/notes/<slug>.md`). |
| **Synthetic fixture** | A committed test page: a real capture trimmed to the markup the extractors use, with every church-identifying string replaced by invented text. |
| **Leak guard** | A test and pre-commit hook that fail if a tracked file's path or content names a church from the church config. |

## 1. Scope

In scope: everything in the Summary.

Assumptions:

- **One sermon per series per date.** Same-date ties inside a series are not expected; the
  tie-break (§3.1) exists only to keep ordering deterministic.
- **Only the preached date matters.** No adapter needs a publish time.
- Weekday teaching sessions and other non-Sunday recordings that a site lists alongside
  sermons are downloaded like any other series. No per-church exclusion setting.

Out of scope (YAGNI):

- Adapters as installable plugins (entry points). Adapters are a registry in code.
- LLM- or heuristic-driven extraction from unknown sites.
- Automatically installing ffmpeg, or bundling it.
- Per-church exclusion patterns.
- Using the audio file's `Last-Modified` header or embedded tags as a date source.

## 2. Platform findings (2026-10-02)

Church-specific findings move to `local/notes/<slug>.md` in M6. Platform-level facts:

**Rock RMS** (observed on one site, generator `Rock v<version>`):

- No public API (`/api/...` returns 401). HTML only.
- Listing: `/sermons?Page=N` shows series cards linking to `/series/<slug>`. Pages past the end
  **repeat the last page** instead of returning nothing.
- Series page `/series/<slug>` lists every sermon in the series on one page. Per sermon: title,
  speaker, date (`May 11, 2025`), and passage after a ` · ` separator, linking to
  `/sermon/<slug>`.
- Sermon page `/sermon/<slug>` has the audio as a plain link (`href` to an S3 object).
- Passages use en dashes (`Romans 1:16–2:1`).
- Page templates are customized per church, so markup can differ between Rock sites.

**Podcast RSS** (observed on the same site's feed, several hundred items over several years):

- Each item has `title`, `link` (sermon page), `guid`, `pubDate`, `enclosure url`, and a prose
  `description`.
- `pubDate` is the preached date with the same fixed time on every item. It carries no
  tie-breaking information.
- Series, speaker, and passage exist only inside the title (`Series: Title`) and description
  (`Speaker: X. Text: Y.`).
- `enclosure type` is `audio/mpeg` even for wav files, so declared types cannot be trusted.
- Formats seen: mostly mp3, some wav (hundreds of MB each), and a few m4a.

## 3. Domain changes (M3)

### 3.1 Ids, series, and ordering

- `SermonKey.sermon_id`, `Series.id`, and `Speaker.id` become `str`.
  - Loud: the WordPress id as decimal digits (`"1234"`).
  - Rock: the sermon, series, or speaker slug.
  - RSS: the item `guid` for sermons; a slugified name for series and speakers.
- `SermonDraft.series` becomes `Series | None`. A sermon with no series has `position` and
  `series_size` of `None`.
- `SermonDraft.published` becomes `datetime | None`. Only Loud fills it.
- Positions (base §3.1) sort each series by `(sermon date, published, natural(id))`, with
  `None` sorting last. `natural` compares digit runs as numbers, so every existing Loud
  position is unchanged. A test pins this against the current Loud fixtures.

### 3.2 Filenames

- `filename(sermon, fmt: AudioFormat, dir_len)` replaces the hardcoded `.mp3` with
  `fmt.extension`.
- A sermon with no series omits the `{series} {position:02}` field under the existing
  empty-field rule (base §3.2).
- The 259-character path limit counts the real extension (`.m4a` and `.wav` are the same
  length as `.mp3`, so no truncation changes).

### 3.3 Audio format

`AudioFormat` enum in `domain/`: `MP3(".mp3")`, `WAV(".wav")`, `M4A(".m4a")`. Format is not a
property of the sermon; it is known only once bytes arrive (§6).

### 3.4 Passages

The passage cleaner normalizes en dash (`–`) and em dash (`—`) to `-` before parsing. `raw`
keeps the original text.

### 3.5 State migration

- `state.db` gets a schema version (`PRAGMA user_version`). Version 0 is the M1/M2 layout.
- Opening a version-0 database migrates it in one transaction to version 1:
  `downloads.sermon_id` becomes `TEXT` (existing integers become digit strings) and a
  `format TEXT NOT NULL DEFAULT 'mp3'` column is added.
- A database with a version newer than the tool knows is E54.
- The catalog cache's `schema_version` is bumped, so every old cache rebuilds on first use.
- The index CSV gains a `format` column; `sermon_id` was already written as text.

## 4. Church config and the adapter registry (M3)

### 4.1 `churches.toml`

Read from the working directory, or `--config PATH` (a top-level option on every command).
Gitignored. Format:

```toml
[churches.grace-fellowship]
name = "Grace Fellowship"
url = "https://grace.example.org"
adapter = "loud-wordpress"

[churches.grace-fellowship-2]
name = "Grace Fellowship 2"
url = "https://grace2.example.org"
adapter = "rock-rms"
# [churches.grace-fellowship-2.options]   # all optional; see the adapter's section
```

- The table key is the church slug. **An existing library keeps working only if its slug is
  unchanged** (downloads and the catalog cache are keyed by slug); `churches.example.toml` and
  the README say so.
- Loading parses the whole file, resolves each `adapter` in the registry, and validates
  `options` with that adapter's Options model (unknown keys rejected). Any failure is E37 and
  happens before any network access.
- `churches.example.toml` (committed) holds one commented example per adapter, using
  `example.org` URLs.

### 4.2 Adapter registry

`sources/registry.py` replaces `sources/churches.py`:

```python
@dataclass(frozen=True)
class Adapter:
    name: str                                   # "loud-wordpress", "rock-rms", "podcast-rss"
    options_model: type[BaseModel]
    detect: Callable[[Homepage, httpx.AsyncClient], Awaitable[Detection | None]]
    make_source: Callable[[Church, BaseModel, httpx.AsyncClient, Clock], SermonSource]

ADAPTERS: dict[str, Adapter]                    # detection order is dict order
```

`Church` gains `adapter: str` and `options: BaseModel`. `Homepage` is the fetched homepage
(final URL after redirects, HTML). `Detection` holds a proposed `name`, `url`, `adapter`, and
`options`.

### 4.3 `sermons add <url> [--slug S] [--name N] [--dry-run]`

1. Fetch the homepage (E39 if unreachable).
2. Run each adapter's detector in order: Loud WordPress, Rock RMS, Podcast RSS. The first
   `Detection` wins. Each detector confirms with one probe request:
   - **Loud:** `GET /wp-json/wp/v2/loud_sermon?per_page=1` returns 200 with a JSON list.
   - **Rock:** a `<meta name="generator">` containing `Rock`, and the listing page contains at
     least one `/series/` link.
   - **Podcast RSS:** a `<link rel="alternate" type="application/rss+xml">` on the homepage,
     or a `podcasts.apple.com/.../id<N>` link resolved through
     `https://itunes.apple.com/lookup?id=<N>` to its `feedUrl`. The feed must parse and have at
     least one item with an enclosure.
3. Propose a slug from the domain (`grace2.example.org` → `grace2`) and a name from
   `og:site_name`, else `<title>`. `--slug` and `--name` override.
4. Print the entry. With `--dry-run`, stop here.
5. Refuse an existing slug (E41). Otherwise append the entry as text (preserving the user's
   comments), then reload and validate the whole file. If validation fails, restore the
   original bytes (E42).

Nothing detected is E40: exit 1, listing each check and why it failed.

### 4.4 CLI changes

- `--church` resolves against the church config. An unknown slug is E38.
- `sermons churches` lists configured churches with their adapter.
- `--transcode-wav` is added to `fetch` (M5).

## 5. Adapters

Each adapter is a package-private module set under `sources/`. Adapters never import each
other (import-linter contract).

### 5.1 Rock RMS (M4)

Until M4, `rock-rms` is registered as a stand-in: its Options model below is real, so a Rock
church's entry loads and `sermons churches` lists it, but its detector reports "not checked"
without a request, and `fetch` for that church is E55. M4 replaces the stand-in's detector
and source.

Options (all optional; defaults match the observed site):

| Option | Default | Meaning |
|---|---|---|
| `listing_path` | `/sermons` | Paginated series listing |
| `page_param` | `Page` | Query parameter for the page number |
| `series_link` | `article.series h3 a[href*="/series/"]` | Series links on a listing page |
| `sermon_item` | `.item-details` | One sermon on a series page |
| `item_link` | `h3 a[href*="/sermon/"]` | Title text and sermon page link, inside an item |
| `item_speaker` | `h4` | Speaker name, inside an item |
| `item_meta` | `small` | `May 11, 2025 · Romans 1:16–2:1`: date, then passages after ` · ` |
| `audio_link` | `.c-sermons__media a[href]` | Audio link on a sermon page |

A series page also shows its newest sermon in a featured block that uses the same item
markup, so items are **deduplicated by sermon URL**. An item matching no `item_link` is
ignored (it is not a sermon).

Catalog build:

1. Fetch listing pages `1, 2, …`, collecting `/series/<slug>` links in page order, and stop at
   the first page that adds no new series. A page that fails is E43 (page 1) or E44 (later).
2. Fetch every series page (at most 3 concurrent, base §5.2). Each yields its sermons in
   order: slug, title, speaker, date, passages. A failed series page is E45. An item without a
   parseable date is E46.
3. Unescape HTML entities, split multiple passages on `;`, and assign positions (§3.1).

`resolve_audio_url` fetches the sermon page and returns the first `audio_link` whose href ends
in an audio extension; none is the existing no-audio skip (base E14).

Archiving hooks: `series_listing` and `parse_series_listing` read series pages exactly as
step 2 does, so Rock series pages get the same freshness check as Loud's.

### 5.2 Podcast RSS (M5)

Options:

| Option | Required | Meaning |
|---|---|---|
| `feed_url` | yes | Written by the detector |
| `title_pattern` | no | Regex with optional named groups `series`, `title` |
| `description_pattern` | no | Regex with optional named groups `speaker`, `passage` |

Example for the observed site:

```toml
title_pattern = '^(?P<series>.+): (?P<title>[^:]+)$'
description_pattern = 'Speaker: (?P<speaker>.+?)\. Text: (?P<passage>.+?)\.'
```

Catalog build:

1. Fetch and parse the feed in one request (defused XML parsing). Unreachable or unparseable
   is E47.
2. Per item: id is `guid` (else the enclosure URL); date is the `pubDate` date in its own UTC
   offset (E49 if missing or unparseable); page URL is `link` (else the enclosure URL, with a
   warning `no_page_link`); audio URL is the enclosure (none is E48).
3. Apply `title_pattern` to the title and `description_pattern` to the description. A pattern
   that does not match leaves those fields empty (title falls back to the whole item title)
   and logs E50. With no patterns, the sermon has no series, speaker, or passages.
4. Series are keyed by name; assign positions (§3.1).

`resolve_audio_url` returns the enclosure URL with no request.

Identity caveat: on feeds whose `guid` is the audio URL, re-uploading a recording under a new
URL makes it a new sermon key. The base spec's adoption of an untracked file with the same
target filename (base §5) prevents a duplicate download; the old `downloads` row is left
stale.

Archiving: RSS has no series pages. `series_listing` is optional in the protocol
(`supports_series_listing: bool`); RSS returns `False` and the archive step skips series pages
for that church. Sermon pages and audio are archived as usual.

## 6. Audio formats, tagging, and transcoding

### 6.1 Format detection (M4)

The downloader reads the first 12 bytes of the response and decides the format:

| Bytes | Format |
|---|---|
| `ID3`, or a frame sync (`0xFF` then top 3 bits of the next byte set) | MP3 |
| `RIFF` at 0 and `WAVE` at 8 | WAV |
| `ftyp` at 4 | M4A |

URL extension and `Content-Type` are ignored. Anything else is E51: the `.part` file is
deleted and the run continues. The final name uses the detected extension, and `downloads`
records the format.

### 6.2 Tagging (M4)

The same fields as base §4.4, written per format by mutagen:

| Format | Container | Fields |
|---|---|---|
| MP3 | ID3v2.3 | unchanged |
| WAV | ID3v2.3 chunk in the RIFF file | same frames as MP3 |
| M4A | MP4 atoms | `©nam` title, `©ART` speaker, `aART` church, `©alb` series, `trkn` position/size, `©day` date, `©gen` `Sermon`, `----:com.apple.iTunes:Scripture`, `----:com.apple.iTunes:Source URL` |

Absent values omit their field, as for MP3. Players such as VLC, foobar2000, and MusicBee
read WAV ID3 chunks; Windows Explorer may not. The manual checklist records what Explorer
shows instead of promising it.

### 6.3 `--transcode-wav` (M5)

- At startup, `ffmpeg` must be on `PATH`, else E52: exit 2 before any download, printing:

  ```text
  --transcode-wav needs ffmpeg, which isn't installed.
  Install it with:   winget install ffmpeg     (Windows)
                     brew install ffmpeg       (macOS)
                     sudo apt install ffmpeg   (Debian/Ubuntu)
  then run the same command again.
  ```

- A downloaded wav is encoded to mp3 (`libmp3lame`, VBR quality from config,
  default `-q:a 4`), the mp3 is tagged and renamed into place, the wav is deleted, and the
  row's `format` becomes `mp3`.
- WAVs already in the library (format `wav` in `downloads`) are transcoded in place on a run
  with the flag, with no re-download.
- A failed transcode is E53: the tagged wav is kept, and the next run with the flag retries.
- At most 2 transcodes run at once (config constant). ffmpeg runs via
  `asyncio.create_subprocess_exec` with an argument list, never a shell string.
- Ctrl+C kills running ffmpeg processes and deletes their partial outputs.
- Archiving is unaffected: the original audio URL is archived.

Disk note: a few dozen wavs add up to tens of GB; transcoded, about a tenth of that.

## 7. Error handling

New rows, continuing base §6. Each row gets one test named after it, as in M1.

| # | Condition | Behavior | Log / exit |
|---|---|---|---|
| E36 | `churches.toml` missing | Print "copy churches.example.toml or run `sermons add <url>`" | exit 2 |
| E37 | Config invalid: TOML syntax, unknown adapter, missing field, invalid or unknown option | Message names the file, church slug, and field | exit 2 |
| E38 | `--church` slug not in config | List configured slugs | exit 2 |
| E39 | `add`: homepage unreachable after retries | — | exit 1 |
| E40 | `add`: no detector matched | List each check and why it failed | exit 1 |
| E41 | `add`: slug already configured | Suggest `--slug` | exit 2 |
| E42 | `add`: file fails validation after append | Restore original bytes | exit 1 |
| E43 | Rock: listing page 1 fails, or has no series links | `CatalogUnavailable` (as base E8); message suggests checking `listing_path` and selectors | error, exit 1 |
| E44 | Rock: a later listing page fails | Stop paging; continue with the series found; catalog incomplete | error |
| E45 | Rock: a series page fails | Exclude its sermons; catalog incomplete | error |
| E46 | Rock: a series item has no parseable date | Exclude that sermon; catalog incomplete | error |
| E47 | RSS: feed unreachable or unparseable | `CatalogUnavailable` | error, exit 1 |
| E48 | RSS: item has no enclosure | Treat as no audio (base E14) | warning `no_audio` |
| E49 | RSS: item `pubDate` missing or unparseable | Exclude the item; catalog incomplete | error |
| E50 | RSS: a configured pattern does not match an item | Leave its fields empty | warning `pattern_unmatched` |
| E51 | Downloaded bytes match no known format | Delete `.part`; skip | error |
| E52 | `--transcode-wav` without ffmpeg on `PATH` | Print install commands | exit 2 |
| E53 | ffmpeg fails or is killed (other than Ctrl+C) | Keep the tagged wav; retry next run | error |
| E54 | `state.db` schema version newer than the tool | "Upgrade sermon-crawler" | exit 2 |
| E55 | `fetch`: the church's adapter is registered but not built yet (Rock RMS before M4) | Message names the church slug, the adapter, and the milestone that builds it; other churches are unaffected | exit 2 |

The RSS `no_page_link` fallback (§5.2) is a warning, not a numbered failure row; it gets a
test alongside E48.

## 8. Public/private split (M3 guard, M6 publish)

### 8.1 What is tracked

| Tracked (public) | Untracked |
|---|---|
| `src/`, `tests/` with synthetic fixtures, `churches.example.toml`, `README.md`, `LICENSE` (GPL-3.0-or-later), `.github/workflows/`, `docs/` (platform-neutral spec and adapter guide) | `churches.toml`, `.env`, `sermons/`, `local/` (real captures, church notes); also `reviews/` and `.superpowers/`, listed in `.gitignore` |

### 8.2 Leak guard (M3)

- `tests/fitness/test_no_church_leaks.py` reads `churches.toml`. For each church it builds
  needles: the slug, the name, and the URL's host without `www.`, matched case-insensitively.
  It scans every path from `git ls-files` (both path and content) and fails on any hit.
- Needles come from every config that exists (`SERMONS_CONFIG`, the repo's `churches.toml`,
  the main checkout's). With none, with a `SERMONS_CONFIG` that is not a file, or with a config
  that yields no needles, the check fails, in CI too. The pytest test runs the same `main()`
  and skips only in CI (`CI=true`) when no config exists, where no private config exists.
- Matching reads text as a person would: HTML entities, URL and JSON `\uXXXX` escapes are
  undone, tags are ignored, `&` also reads "and", a leading "St" also reads "Saint", and each
  file is read as UTF-8, cp1252, UTF-16 and UTF-32.
- A pre-commit hook runs the same check on staged files.
- **Baseline ratchet:** M3 starts with many legitimate hits (M1 fixtures, docs). A baseline
  file `tests/fitness/leak_baseline.txt` lists the paths allowed to contain needles. The
  baseline is exempt from scanning. The test fails both on hits outside the baseline and on
  baseline entries that no longer have hits, so the list can only shrink; an entry new or widened
  against `HEAD` (empty when `HEAD` has no baseline) is refused. M6 empties it and
  deletes it.

### 8.3 Synthetic fixtures (M6)

- Real captures move to `local/fixtures/<slug>/`, with a substitution map
  `local/fixtures/<slug>/map.toml` (real string → invented string).
- Each committed fixture is the real capture, hand-trimmed to the markup the extractors use,
  with the map applied.
- An equivalence test (`-m local`, run only when `local/fixtures/` exists) asserts, for every
  fixture, `extract(synthetic) == substitute(extract(real))`. This proves the swap lost no
  coverage. It runs once at the swap and again whenever a fixture is regenerated.

### 8.4 Live smoke tests

`-m live` tests read `churches.toml` and run one probe per configured church through its
adapter: Loud and Rock pick the first series on the live site and resolve one sermon's audio
URL with a HEAD request; RSS fetches the feed and HEADs the first enclosure. With no config
they skip.

As built (v0.3.0): only the Loud tests exist. They take their church from `churches.toml` and
the pages and sermons to check from the git-ignored `local/live.toml` (format in
`tests/test_live.py`), and download two real sermons into a temporary folder. Rock (M4) and
RSS (M5) add their probes.

### 8.5 Docs

- M6 rewrites the spec as one platform-neutral document (base spec + this extension), using
  invented examples. Church-specific findings move to `local/notes/<slug>.md`.
- The milestone plans and the dated specs stay tracked and are published, with invented
  values.
- From M6 on, plans and specs must pass the leak guard.

### 8.6 Fresh-history publish (M6)

1. With the leak baseline empty and every gate green, create an orphan branch with one
   commit of the current tree.
2. Run the leak guard against that commit's tree and grep its single commit message.
3. **The user approves** the GitHub repo name and visibility, and the push itself.
4. Push the orphan branch as `main` of the new GitHub repo. Development continues on it; the
   old branch remains locally as the private record.

### 8.7 README

**Functional part**, written for someone who wants sermons, not code. Technical detail
appears only as what to type.

- What it does: downloads a church's sermon recordings into a folder, named and labelled so
  they sort and display well in a music player, and can save copies to the Internet Archive.
- Getting started: what to install, and the one setup command.
- Adding your church: `sermons add https://yourchurch.org`, what you will see, and what to do
  if the site is not recognized.
- Downloading sermons, leading with a combined example
  (`sermons fetch --church grace --speaker williams --from 2026-01-01 --to 2026-06-30`), then
  each filter. Different filters must all match; repeating a filter means "any of these".
- Other things you can do: a spreadsheet listing without downloading (`--index`); only saving
  to the Internet Archive (`--archive-only`) or skipping it (`--no-archive`); shrinking huge
  recordings (`--transcode-wav`, which needs the free ffmpeg program).
- What you get: a sample filename, how files look in a player, where the spreadsheet goes.
- Internet Archive account (optional): what it gets you, and where to put the keys.
- When something goes wrong: re-running is always safe and never downloads twice; where the
  problem log is and how to read it; what the exit messages mean.
- Please be polite: it downloads slowly on purpose; use it for personal and archival purposes
  and respect each church's wishes.

**Technical part:**

- Architecture: layers and import rules; data flow of a run.
- Adapters: the Source protocol, the registry, and a step-by-step guide to adding one
  (Options model, Detector, Source, synthetic fixtures, live probe).
- Church config reference: every key and every adapter option.
- State: library layout, `state.db` tables and migrations, the catalog cache.
- Errors: link to the error-row catalog.
- Development: toolchain, gates, testing (unit, property, live, local), the leak guard,
  contributing.

## 9. Testing and gates

In addition to base §8 (all of which still applies):

- **Domain (M3):**
  - Natural-id ordering reproduces every existing Loud position (fixture-pinned).
  - Property: a filename for a sermon with no series still splits into exactly its non-empty
    fields; extension always matches `fmt`.
  - Passage parsing accepts en and em dashes; idempotence still holds.
- **Config (M3):** loading valid and invalid files (E36–E38); each Options model rejects
  unknown keys; `churches.example.toml` loads cleanly once its examples are uncommented.
- **`add` (M3–M5):** each detector on a matching and a non-matching synthetic homepage;
  detection order; slug and name proposal; `--dry-run` writes nothing; append preserves
  comments; rollback on validation failure (E39–E42).
- **Migration (M3):** a version-0 `state.db` fixture migrates to version 1 with ids as text
  and `format = 'mp3'`; E54.
- **Rock (M4):** pagination stop on a repeated page; series, item, and audio extraction from
  fixtures; E43–E46; archiving hooks parse a series page.
- **Formats and tags (M4):** format detection on minimal headers per format and on garbage
  (E51); WAV and M4A tag round trips, including omitted fields.
- **RSS (M5):** item extraction; pattern application, non-matching patterns (E50); guid and
  link fallbacks; date in the item's own offset; E47–E49;
  `supports_series_listing` false skips series archiving.
- **Transcode (M5):** a fake `ffmpeg` executable on a temp `PATH` for success, failure (E53),
  and missing (E52); in-place upgrade of an existing wav; Ctrl+C cleanup; one opt-in test
  (`-m ffmpeg`) with the real binary.
- **Fitness:** import-linter contracts gain "adapters do not import each other"; the leak
  guard (M3).
- **Manual checklist additions:** a wav and an m4a file in a player and in Windows Explorer
  (record what Explorer shows); a transcoded file plays and keeps its tags; the README's
  functional part read cold by someone who has not used the tool.
- **CI (M6):** GitHub Actions runs the base gates; live, local, and ffmpeg markers are
  excluded.
