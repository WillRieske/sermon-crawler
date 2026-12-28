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
        "no audio 1, archived 0, already archived 0, archive submitted 0, archive deferred 0, "
        "series fresh 0, series resaved 0, warnings 1, errors 0"
    )
    assert f"Index: {tmp_path / 'i.csv'}" in lines
    assert f"Warning log: {log.warnings_path}" in lines
    assert not any(line.startswith("Error log") for line in lines)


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
