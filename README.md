# sermon-crawler

Downloads a church's sermon recordings as consistently named, ID3-tagged mp3 files, or
writes a CSV table of contents of them, and saves the sermon pages, mp3s, and series pages
to the Internet Archive's Wayback Machine. The design is in
[the spec](docs/superpowers/specs/2026-10-01-sermon-crawler-design.md) and
[its multi-church extension](docs/superpowers/specs/2026-10-02-sermon-crawler-multi-church-design.md).

This repository was published as a single commit; commit IDs cited in `docs/` refer to the
private development history.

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
  reads a different church config file.

To archive with Internet Archive keys (strongly recommended; see [Archiving](#archiving)),
copy `.env.example` to `.env` and fill in both keys.

## Use

The `--church` value is a slug from your config: `grace` after the `add` example above, or
`grace-fellowship` in `churches.example.toml`.

```bash
uv run sermons churches
uv run sermons fetch --church grace --from 2024-01-01 --to 2024-06-30
uv run sermons fetch --church grace --speaker bob --series genesis
uv run sermons fetch --church grace --book luke --dry-run
uv run sermons fetch --church grace --index
uv run sermons fetch --church grace --no-archive
uv run sermons fetch --church grace --archive-only
```

- **Filters:** different flags combine with AND; a repeated flag combines with OR.
  `--speaker` and `--series` match name substrings, and `--book` accepts aliases (`1 Cor`,
  `Jn`).
- **`--dry-run`** prints the target filenames without fetching or archiving anything else.
- **`--index`** writes `index.csv` instead of downloading. The index accumulates across runs.
  Its `format` column is the downloaded file's format (`mp3`), and is empty for a sermon not
  yet downloaded.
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
  Grace Fellowship/        mp3s and index.csv
  .state/
    catalog/               cached catalog per church
    state.db               what has been downloaded and archived; an older layout
                           is upgraded on first use, and a newer one is refused
    runs/<stamp>/          errors.jsonl and warnings.jsonl for each run
```

## Exit codes

| Code | Meaning |
|---|---|
| 0 | No errors (warnings never count) |
| 1 | Errors were logged; see the run's `errors.jsonl`. For `sermons add`: the site could not be reached or recognized, or the new entry was rejected and the file left as it was |
| 2 | Bad arguments, conflicting flags, only one Internet Archive key set, a `--speaker`/`--series` that matches nothing, a missing or invalid `churches.toml`, an unknown `--church`, a `sermons add` slug already in use, or a `state.db` written by a newer version |
| 3 | The library is locked by another run, or no catalog could be loaded |
| 130 | Interrupted with Ctrl+C |

## Development

```bash
uv run ruff format . && uv run ruff check --fix . && uv run lint-imports && uv run mypy && uv run pytest --no-testmon -n auto -q -m "not live"
uv run pytest --no-testmon -m live
```

The first command includes the leak test, which fails without your own `churches.toml` (see
Leak guard below); create one first, for example with `sermons add`.

The second command is opt-in. It checks the extractors and downloads two real sermons into a
temporary folder, from the site your git-ignored `local/live.toml` names (the format is in
`tests/test_live.py`); without that file it skips. In a git worktree, set `SERMONS_CONFIG` and `SERMONS_LIVE` to the
main checkout's files. It never archives. For a fast loop while editing, run bare
`uv run pytest`: testmon runs only the tests affected by your changes.

Mutation testing of the pure core is on demand, not part of the gate, and slow:

```bash
uv run python scripts/mutation_gate.py
```

It mutates each targeted `domain/` module (the ones with logic worth mutating: `naming.py`,
`bible.py`, `positions.py`, `filters.py`) against its own tests and records the results in
`docs/mutation/`, including the table of known surviving mutants. The exit code is 0 when every target passes,
1 when mutants survived (weak tests), 2 for an unknown target, and 3 when the gate itself could
not reach a verdict (a red baseline, a missing or malformed report): fix the gate, not the tests.

**Leak guard.** With your own `churches.toml` in the repo root,
`tests/fitness/test_no_church_leaks.py` and a pre-commit hook fail when a tracked file's
path or content names one of your churches (its slug, name, or website host). Files that
already did when the guard arrived are listed in `tests/fitness/leak_baseline.txt`. An entry
that no longer names a church must be removed, so the list only shrinks.

Every config that exists counts: `SERMONS_CONFIG`, the repo's `churches.toml`, and the main
checkout's, so a smaller `SERMONS_CONFIG` never hides a church. Without any config, with a
`SERMONS_CONFIG` that is not a file, or with a config that names no churches, the hook fails on
purpose, even under `CI=true`, so a missing config is never a silent pass. The full-tree leak
test runs the same check as the hook, including the baseline growth check, and skips in CI
(`CI=true`) only when there is no config, so CI cannot catch a church name; only a local run
with your own config does. Before committing, create your own `churches.toml` (for example with
`sermons add`).

The guard also finds a name written as an HTML entity, in URL or JSON `\uXXXX` escapes, split
by HTML tags, with `&` as "and", with a leading "St." as "Saint", and in files encoded as
cp1252, UTF-16 or UTF-32.

## License

GPL-3.0-or-later. See [`LICENSE`](LICENSE).
