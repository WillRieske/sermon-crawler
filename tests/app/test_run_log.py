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
    log.warning("resolve", "no_audio", "no audio", sermon_id="7", url="https://x/")
    assert log.warnings_path.exists()
    assert not log.errors_path.exists()


def test_entries_carry_every_spec_field(tmp_path: Path) -> None:
    log = RunLog(tmp_path / "run", "grace-fellowship", FakeClock())
    log.error("download", "DownloadRejected", "got html", sermon_id="7", url="https://x/a.mp3")
    log.error("resolve", "RuntimeError", "bug", traceback="Traceback ...")
    assert log.error_count == 2
    first, second = lines(log.errors_path)
    assert first == {
        "timestamp": "2026-10-01T12:00:00+00:00",
        "church": "grace-fellowship",
        "sermon_id": "7",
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


def test_unexpected_records_the_type_message_and_traceback(tmp_path: Path) -> None:
    log = RunLog(tmp_path / "run", "grace-fellowship", FakeClock())
    try:
        raise RuntimeError("boom")
    except RuntimeError as exc:
        log.unexpected("archive", exc, sermon_id="7", url="https://x/a")
    try:
        raise KeyError
    except KeyError as exc:
        log.unexpected("archive", exc)
    first, second = lines(log.errors_path)
    assert (first["kind"], first["message"], first["sermon_id"]) == ("RuntimeError", "boom", "7")
    assert "RuntimeError: boom" in str(first["traceback"])
    assert second["message"] == "KeyError"  # an empty message falls back to the type name
    assert second["url"] is None
    assert log.error_count == 2
