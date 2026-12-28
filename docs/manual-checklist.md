# Manual checklist

Things no automated test can judge (spec section 8). Run these after changing tagging,
naming, indexing, archiving, shutdown, church config, or the state layout.

- [ ] Play a downloaded mp3 in a media player. Check that its title, artist (speaker),
      album (series), track (`n/size`), date, and genre (`Sermon`) display.
- [ ] In Windows Explorer, open the file's Properties > Details and check the same tags.
- [ ] Open `index.csv` in Excel. Check that en dashes and accented names display
      correctly and that each column holds what its header says.
- [ ] Press Ctrl+C during a download. Check that no `.part` file and no half-written
      `index.csv` remain, and that the next run starts without a lock error.
- [ ] After an archiving run, open one Wayback snapshot each of a sermon page, an mp3, and
      a series page (`https://web.archive.org/web/*/<url>`). Check that each opens and
      shows the page or plays the audio.
- [ ] Without keys (`IA_ACCESS_KEY` and `IA_SECRET_KEY` unset, no `.env`), run
      `--archive-only` for one sermon (`--from` and `--to` on its date). Check that the run
      exits 0 and records the page as `submitted`, and that a run a day later finds the
      snapshot and records it `archived`. The SPN2 doc does not describe anonymous
      submissions, so this is the only check that they work.
- [ ] Run once with keys and press Ctrl+C while archiving. Check that no `.part` file
      remains, the next run starts without a lock error, and it re-checks the URL that was
      in flight.
- [ ] Run `uv run sermons add <a Loud church's website> --dry-run`. Check that it says
      `loud-wordpress` and proposes a sensible slug (from the domain) and name (from the
      site), and that nothing was written.
- [ ] Copy a library that M2 downloaded into, and run `fetch` on the copy with M3 for
      sermons it already holds. Check that nothing downloads again (the summary counts them
      as `skipped`), that `.state/state.db` still opens, and that an `--index` run keeps the
      old `index.csv` rows and adds a `format` column.
