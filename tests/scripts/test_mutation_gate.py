"""The mutation gate's driver decides whether the gate passed, so its failure paths are held
down here: a gate that cannot fail is not a gate (a sibling project learned this the hard way).
"""

from __future__ import annotations

import importlib.util
import json
import tomllib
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


def _report(results: list[Any]) -> dict[str, Any]:
    """A chunk report as the plugin writes it: its own count of the results beside them."""
    return {"summary": {"total": len(results)}, "results": results}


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


def test_a_failed_collect_run_is_refused_with_pytests_own_words() -> None:
    with pytest.raises(driver.GateFailure, match="exited 1") as refused:
        driver.parse_collected("", 1, "ERROR: usage: pytest [options]\nunrecognized arguments")
    assert "unrecognized arguments" in str(refused.value)


@pytest.mark.parametrize("returncode", [4, 5])
def test_a_missing_or_empty_pinned_file_is_named_as_such(returncode: int) -> None:
    """Real pytest exits 4 for a missing file and 5 for one with no tests, never 0."""
    stdout = "\nno tests collected in 0.01s\n"
    stderr = "ERROR: file or directory not found: tests/domain/test_renamed_away.py"
    with pytest.raises(driver.GateFailure, match="renamed, moved, emptied, or deleted") as refused:
        driver.parse_collected(stdout, returncode, stderr)
    assert "test_renamed_away.py" in str(refused.value)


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
    path.write_text(json.dumps(_report([_result("g001", "zapped")])), encoding="utf-8")
    assert driver.read_chunk_report(path, 0)["results"][0]["gremlin_id"] == "g001"


def test_a_mutant_zapped_in_any_chunk_is_zapped() -> None:
    merged = driver.merge_reports(
        [_report([_result("g001", "survived")]), _report([_result("g001", "zapped")])]
    )
    assert (merged["summary"]["zapped"], merged["summary"]["unresolved"]) == (1, 0)


def test_an_error_in_one_chunk_cannot_hide_a_survivor_in_another() -> None:
    merged = driver.merge_reports(
        [_report([_result("g001", "error")]), _report([_result("g001", "survived")])]
    )
    assert (merged["summary"]["survived"], merged["summary"]["unresolved"]) == (1, 1)


def test_every_mutant_lands_in_exactly_one_status_bucket() -> None:
    buckets = ["zapped", "survived", "error", "timeout", "pardoned"]
    reports = [_report([_result(f"g{n:03d}", status)]) for n, status in enumerate(buckets)]
    summary = driver.merge_reports(reports)["summary"]
    assert summary["total"] == 5
    assert sum(summary[bucket] for bucket in buckets) == 5
    assert summary["unresolved"] == 3  # survived, error, timeout


def test_an_unrecognised_status_is_refused() -> None:
    with pytest.raises(driver.GateFailure, match="unknown gremlin status"):
        driver.merge_reports([_report([_result("g001", "skipped")])])


@pytest.mark.parametrize("field", driver.REQUIRED_RESULT_FIELDS)
def test_a_result_missing_a_field_the_driver_reads_is_refused(field: str) -> None:
    """Evidence and the survivor printer index these on every result; a bare KeyError there
    would skip every target queued after it."""
    result = _result("g001", "survived")
    del result[field]
    with pytest.raises(driver.GateFailure, match=f"missing its '{field}' field"):
        driver.merge_reports([_report([result])])


def test_a_report_without_a_results_list_is_refused() -> None:
    """Read as zero mutants it would overwrite a target's evidence with an empty record."""
    with pytest.raises(driver.GateFailure, match="no 'results' list"):
        driver.merge_reports([{"summary": {"total": 5}}])


def test_a_truncated_results_list_is_refused() -> None:
    truncated = {"summary": {"total": 3}, "results": [_result("g001", "zapped")]}
    with pytest.raises(driver.GateFailure, match="declares 3 gremlins but lists 1"):
        driver.merge_reports([truncated])


def test_a_report_with_no_summary_total_is_refused() -> None:
    with pytest.raises(driver.GateFailure, match="declares None gremlins"):
        driver.merge_reports([{"results": [_result("g001", "zapped")]}])


def test_a_non_dict_result_is_refused() -> None:
    with pytest.raises(driver.GateFailure, match="not a dict"):
        driver.merge_reports([_report(["not a dict"])])


@pytest.mark.parametrize(("total", "unresolved", "verdict"), [(8, 0, 0), (8, 1, 1), (0, 0, 1)])
def test_the_verdict_passes_only_a_clean_target_that_had_mutants(
    total: int, unresolved: int, verdict: int
) -> None:
    assert driver.gate_verdict({"total": total, "unresolved": unresolved}) == verdict


def test_evidence_keeps_only_deterministic_fields(tmp_path: Path) -> None:
    merged = driver.merge_reports(
        [_report([_result("g002", "survived"), _result("g001", "zapped")])]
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


def test_a_target_that_was_never_mutated_is_not_a_clean_sweep() -> None:
    never = {"target": "src/x/church.py", "summary": {"total": 0}, "not_zapped": []}
    table = driver.render_survivors_table([never])
    assert "No surviving mutants." not in table
    assert "Not mutated (0 mutants): `church.py`." in table


def test_a_clean_target_is_not_blamed_for_an_unmutated_one() -> None:
    clean = {"target": "src/x/bible.py", "summary": {"total": 4}, "not_zapped": []}
    never = {"target": "src/x/church.py", "summary": {"total": 0}, "not_zapped": []}
    table = driver.render_survivors_table([clean, never])
    assert "No surviving mutants." not in table  # the unmutated target is not proven clean
    (unmutated_line,) = [line for line in table.splitlines() if line.startswith("Not mutated")]
    assert unmutated_line == "Not mutated (0 mutants): `church.py`."


def test_unmutated_targets_are_named_beside_survivors() -> None:
    survivor = {
        "target": "src/x/naming.py",
        "summary": {"total": 4},
        "not_zapped": [
            {
                "gremlin_id": "g1",
                "status": "survived",
                "line_number": 3,
                "operator": "comparison",
                "description": "a",
            }
        ],
    }
    never = {"target": "src/x/church.py", "summary": {"total": 0}, "not_zapped": []}
    table = driver.render_survivors_table([survivor, never])
    assert "| naming.py | 3 |" in table
    assert "Not mutated (0 mutants): `church.py`." in table


def test_the_survivors_table_is_rebuilt_from_every_evidence_file(tmp_path: Path) -> None:
    for name, status in [("naming", "survived"), ("bible", "zapped")]:
        merged = driver.merge_reports([_report([_result("g001", status)])])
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
        _report([_result("g001", "survived")]),
        _report([_result("g001", "zapped")]),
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
    assert driver.run_target(target, ("tests/domain/test_naming.py",)) == driver.GATE_ERROR
    assert "GATE ERROR" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_a_survived_mutant_fails_the_target_without_being_a_gate_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    node_ids = ["tests/domain/test_naming.py::test_a"]
    monkeypatch.setattr(driver, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(driver, "COVERAGE_DIR", tmp_path / "coverage")
    monkeypatch.setattr(driver, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(driver, "collect_node_ids", lambda subset: node_ids)
    monkeypatch.setattr(
        driver,
        "run_chunk",
        lambda target, chunk, report_dir: _report([_result("g1", "survived")]),
    )
    target = "src/sermon_crawler/domain/naming.py"
    assert driver.run_target(target, ("tests/domain/test_naming.py",)) == 1


def test_a_corrupt_chunk_report_is_a_gate_error_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report_path = tmp_path / "gremlins.json"
    monkeypatch.setattr(driver, "FIXED_JSON_REPORT_PATH", report_path)
    monkeypatch.setattr(driver, "COVERAGE_DIR", tmp_path / "coverage")
    monkeypatch.setattr(driver, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(driver, "collect_node_ids", lambda subset: ["tests/a.py::test_a"])

    def killed_mid_write(*args: object, **kwargs: object) -> object:
        # run_chunk deletes any stale report first, so a corrupt one comes from this run.
        report_path.write_text('{"results": [', encoding="utf-8")
        return driver.subprocess.CompletedProcess([], 1)

    monkeypatch.setattr(driver.subprocess, "run", killed_mid_write)
    target = "src/sermon_crawler/domain/naming.py"
    assert driver.run_target(target, ("tests/domain/test_naming.py",)) == driver.GATE_ERROR
    assert "unreadable" in capsys.readouterr().err
    assert not (tmp_path / "evidence").exists()


def test_a_report_that_is_not_an_object_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "gremlins.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(driver.GateFailure, match="not a report object"):
        driver.read_chunk_report(path, 0)


def test_a_corrupt_report_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "gremlins.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(driver.GateFailure, match="unreadable"):
        driver.read_chunk_report(path, 0)


def test_main_runs_a_repeated_target_once(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[str] = []
    first = driver.TARGETS[0][0]

    def fake_run_target(target: str, subset: tuple[str, ...]) -> int:
        ran.append(target)
        return 0

    monkeypatch.setattr(driver, "run_target", fake_run_target)
    monkeypatch.setattr(
        driver, "write_survivors_table", lambda evidence_dir: driver.EVIDENCE_DIR / "survivors.md"
    )
    assert driver.main([first, first]) == 0
    assert ran == [first]


def test_main_leaves_the_survivors_table_alone_after_a_gate_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    written: list[object] = []
    first = driver.TARGETS[0][0]
    monkeypatch.setattr(
        driver,
        "run_target",
        lambda target, subset: driver.GATE_ERROR if target == first else 0,
    )
    monkeypatch.setattr(driver, "write_survivors_table", lambda evidence_dir: written.append(1))
    assert driver.main([]) == driver.EXIT_GATE_ERROR
    assert written == []  # stale evidence must not be re-presented as this run's
    assert "survivors table not regenerated" in capsys.readouterr().err


def test_main_tells_a_failed_target_from_one_that_could_not_be_judged(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A wrapper must be able to tell weak tests (1) from a broken gate (3)."""
    first, second = driver.TARGETS[0][0], driver.TARGETS[1][0]
    codes = {first: driver.GATE_ERROR, second: 1}
    monkeypatch.setattr(driver, "run_target", lambda target, subset: codes.get(target, 0))
    monkeypatch.setattr(driver, "write_survivors_table", lambda evidence_dir: evidence_dir)
    assert driver.main([]) == driver.EXIT_GATE_ERROR  # the unknown verdict wins
    err = capsys.readouterr().err
    assert f"could not be judged: {first}" in err
    assert f"GATE FAILED - 1 target(s): {second}" in err


def test_the_exit_codes_are_distinct() -> None:
    codes = [0, 1, 2, driver.EXIT_GATE_ERROR]
    assert len(set(codes)) == len(codes)
    assert driver.GATE_ERROR == 2  # run_target's own result, never main's exit code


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


def _ini_addopts() -> str:
    """pyproject's ``[tool.pytest.ini_options] addopts``, as the plugin's subprocesses see it."""
    with (REPO_ROOT / "pyproject.toml").open("rb") as handle:
        return str(tomllib.load(handle)["tool"]["pytest"]["ini_options"]["addopts"])


def test_the_effective_addopts_of_every_pytest_invocation_exclude_testmon() -> None:
    """Under an active testmon a chunk can deselect the very test that kills a mutant.

    pytest-gremlins re-injects the ini ``addopts`` into its coverage pre-scan and per-mutant
    subprocesses, so ``--no-testmon`` on the outer command is not enough: the ini value itself
    must be overridden, and the override must keep every other option the ini sets.
    """
    prefix = driver.PYTEST_PREFIX
    assert prefix[:3] == ["uv", "run", "pytest"]
    assert "--no-testmon" in prefix
    overrides = [prefix[i + 1] for i, arg in enumerate(prefix[:-1]) if arg == "-o"]
    assert overrides == [f"addopts={driver.PYTEST_ADDOPTS}"]
    assert "--testmon" not in driver.PYTEST_ADDOPTS.split()
    assert driver.PYTEST_ADDOPTS.split() == [
        option for option in _ini_addopts().split() if option != "--testmon"
    ]
    source = DRIVER_PATH.read_text(encoding="utf-8")
    assert source.count('"pytest"') == 1, "only PYTEST_PREFIX may spell out the pytest argv"


@pytest.fixture
def chunk_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``run_chunk`` pointed at a scratch report path; returns that path."""
    report_path = tmp_path / "coverage" / "gremlins.json"
    report_path.parent.mkdir()
    monkeypatch.setattr(driver, "FIXED_JSON_REPORT_PATH", report_path)
    return report_path


def test_a_red_baseline_is_refused_even_when_every_mutant_looks_zapped(
    chunk_run: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plugin maps every failure to ZAPPED when the unmutated run is red, so only the
    chunk's own exit status can tell a broken pinned test from a healthy gate."""

    def red_baseline(*args: object, **kwargs: object) -> object:
        chunk_run.write_text(json.dumps(_report([_result("g001", "zapped")])), encoding="utf-8")
        return driver.subprocess.CompletedProcess([], 1)

    monkeypatch.setattr(driver.subprocess, "run", red_baseline)
    with pytest.raises(driver.GateFailure, match="fail on unmutated code"):
        driver.run_chunk("src/x/naming.py", ["tests/a.py::test_a"], tmp_path / "out")
    assert not (tmp_path / "out" / "gremlins.json").exists()  # no copy of an untrusted report


def test_a_green_chunk_keeps_a_copy_of_its_report(
    chunk_run: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def green(*args: object, **kwargs: object) -> object:
        chunk_run.write_text(json.dumps(_report([_result("g001", "zapped")])), encoding="utf-8")
        return driver.subprocess.CompletedProcess([], 0)

    monkeypatch.setattr(driver.subprocess, "run", green)
    report = driver.run_chunk("src/x/naming.py", ["tests/a.py::test_a"], tmp_path / "out")
    assert report["results"][0]["gremlin_id"] == "g001"
    assert (tmp_path / "out" / "gremlins.json").is_file()


@pytest.mark.parametrize("returncode", [2, 4, 5])
def test_a_chunk_that_wrote_nothing_does_not_inherit_an_earlier_chunks_report(
    chunk_run: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    """The stale report sits at the fixed path; only ``run_chunk``'s up-front delete stops a
    pytest that died before writing its own from being read as the previous chunk's result."""
    chunk_run.write_text(json.dumps(_report([_result("g001", "zapped")])), encoding="utf-8")
    monkeypatch.setattr(
        driver.subprocess,
        "run",
        lambda *args, **kwargs: driver.subprocess.CompletedProcess([], returncode),
    )
    with pytest.raises(driver.GateFailure, match="did not run"):
        driver.run_chunk("src/x/naming.py", ["tests/a.py::test_a"], tmp_path / "out")


@pytest.fixture
def recorded_argv(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Every argv ``subprocess.run`` is asked to launch; each call is a green exit."""
    calls: list[list[str]] = []

    def record(argv: list[str], *args: object, **kwargs: object) -> object:
        calls.append(list(argv))
        stdout = "tests/a.py::test_a\n\n1 test collected in 0.01s\n"
        return driver.subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(driver.subprocess, "run", record)
    return calls


def test_the_collect_launch_starts_with_the_pytest_prefix(recorded_argv: list[list[str]]) -> None:
    driver.collect_node_ids(("tests/a.py",))
    assert recorded_argv[0][: len(driver.PYTEST_PREFIX)] == driver.PYTEST_PREFIX


def test_the_chunk_launch_starts_with_the_pytest_prefix(
    chunk_run: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argvs: list[list[str]] = []

    def record(argv: list[str], *args: object, **kwargs: object) -> object:
        argvs.append(list(argv))
        chunk_run.write_text(json.dumps(_report([_result("g001", "zapped")])), encoding="utf-8")
        return driver.subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(driver.subprocess, "run", record)
    driver.run_chunk("src/x/naming.py", ["tests/a.py::test_a"], tmp_path / "out")
    assert argvs[0][: len(driver.PYTEST_PREFIX)] == driver.PYTEST_PREFIX
    assert "--gremlins" in argvs[0]


def test_a_red_baseline_is_a_gate_error_and_leaves_no_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def red_baseline(target: str, chunk: list[str], report_dir: Path) -> dict[str, Any]:
        raise driver.GateFailure("pytest --gremlins exited 1: the pinned tests fail")

    monkeypatch.setattr(driver, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(driver, "COVERAGE_DIR", tmp_path / "coverage")
    monkeypatch.setattr(driver, "EVIDENCE_DIR", tmp_path / "evidence")
    monkeypatch.setattr(driver, "collect_node_ids", lambda subset: ["tests/a.py::test_a"])
    monkeypatch.setattr(driver, "run_chunk", red_baseline)
    target = "src/sermon_crawler/domain/naming.py"
    assert driver.run_target(target, ("tests/a.py",)) == driver.GATE_ERROR
    assert "pinned tests fail" in capsys.readouterr().err
    assert not (tmp_path / "evidence").exists()
