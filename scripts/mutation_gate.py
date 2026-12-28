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
that wrote no report or ran against a red baseline, a report that does not add up, an
unknown status, and a target with no mutants.

Exit codes: 0 every target passed; 1 at least one target failed (mutants survived, or none
existed) and none errored; 2 usage error (an unknown target); 3 a target could not be judged
(the gate itself is broken, so its verdict is unknown), which wins over 1.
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

#: pyproject's ``addopts`` minus ``--testmon`` (a test pins that relation). pytest-gremlins
#: re-injects the ini ``addopts`` into its coverage pre-scan and per-mutant subprocesses, so
#: ``--no-testmon`` on the outer command never reaches them; overriding the ini value does.
PYTEST_ADDOPTS = "-ra --strict-markers"

#: Every pytest this driver launches. Testmon must be off everywhere: a narrowed chunk reports
#: a killable mutant as survived.
PYTEST_PREFIX = ["uv", "run", "pytest", "--no-testmon", "-o", f"addopts={PYTEST_ADDOPTS}"]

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


#: ``run_target``'s result when it could not judge the target (as opposed to 1: it failed).
GATE_ERROR = 2

#: ``main``'s exit code for the same condition; 2 stays the usage error's.
EXIT_GATE_ERROR = 3

#: ``pytest --collect-only`` exits 4 for a missing path and 5 when nothing was collected.
NO_TESTS_EXIT_CODES = (4, 5)

#: Fields of a gremlin result that the driver reads; a plugin that drops one is a GateFailure.
REQUIRED_RESULT_FIELDS = ("gremlin_id", "status", "line_number", "operator", "description")


class GateFailure(Exception):
    """The gate could not produce a trustworthy verdict."""


def _is_node_id(line: str) -> bool:
    """Collected node IDs are unindented and contain ``::``; tracebacks are indented."""
    return "::" in line and not line.startswith((" ", "\t"))


def _tail(*streams: str, lines: int = 10) -> str:
    """The last few non-blank lines of pytest's output, to say why it failed."""
    kept = [line for stream in streams for line in stream.splitlines() if line.strip()]
    return "\n".join(kept[-lines:])


def parse_collected(stdout: str, returncode: int, stderr: str = "") -> list[str]:
    """The node IDs ``pytest --collect-only -q`` printed, checked against its own count."""
    if returncode in NO_TESTS_EXIT_CODES:
        msg = (
            f"the test subset collected no tests (pytest exited {returncode}): a pinned test "
            f"file has been renamed, moved, emptied, or deleted\n{_tail(stdout, stderr)}"
        )
        raise GateFailure(msg.rstrip())
    if returncode != 0:
        msg = f"pytest --collect-only exited {returncode}\n{_tail(stdout, stderr)}"
        raise GateFailure(msg.rstrip())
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
    return parse_collected(result.stdout, result.returncode, result.stderr)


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
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        msg = f"pytest --gremlins exited {returncode} and left an unreadable {path}: {exc}"
        raise GateFailure(msg) from exc
    if not isinstance(report, dict):
        msg = f"{path} holds a {type(report).__name__}, not a report object"
        raise GateFailure(msg)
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
    if result.returncode != 0:
        # The plugin zaps every mutant when a test fails on unmutated code, so a red baseline
        # would otherwise pass as a clean sweep.
        msg = (
            f"pytest --gremlins exited {result.returncode}: the pinned tests fail on unmutated "
            "code, or the run was interrupted or errored (see the pytest output above)"
        )
        raise GateFailure(msg)
    (report_dir / "gremlins.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def _results_of(report: dict[str, Any]) -> list[Any]:
    """A chunk report's results, checked against the plugin's own total (not its per-status counts).

    The gate reads each result's own ``status``, so a wrong per-status count cannot change the
    verdict; only a truncated list (total != len(results)) is detected here.
    """
    results = report.get("results")
    if not isinstance(results, list):
        msg = "a chunk report has no 'results' list: the plugin's report format has changed"
        raise GateFailure(msg)
    summary = report.get("summary")
    declared = summary.get("total") if isinstance(summary, dict) else None
    if declared != len(results):
        msg = (
            f"a chunk report declares {declared!r} gremlins but lists {len(results)}: "
            "the report is truncated or its format has changed"
        )
        raise GateFailure(msg)
    return results


def merge_reports(reports: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """One result per mutant, keeping each mutant's strongest status across chunks."""
    by_id: dict[str, dict[str, Any]] = {}
    for report in reports:
        for result in _results_of(report):
            # A malformed entry is a GateFailure, not a traceback that skips the other targets.
            if not isinstance(result, dict):
                msg = f"a gremlin result is not a dict: {type(result).__name__}"
                raise GateFailure(msg)
            for field in REQUIRED_RESULT_FIELDS:
                if field not in result:
                    msg = f"a gremlin result is missing its {field!r} field"
                    raise GateFailure(msg)
            status = result["status"]
            gremlin_id = result["gremlin_id"]
            if status not in STATUS_RANK:
                msg = (
                    f"unknown gremlin status {status!r} for {gremlin_id}: the "
                    "plugin's status vocabulary has changed"
                )
                raise GateFailure(msg)
            previous = by_id.get(gremlin_id)
            if previous is None or STATUS_RANK[status] > STATUS_RANK[previous["status"]]:
                by_id[gremlin_id] = result
    merged = list(by_id.values())
    counts = dict.fromkeys(STATUS_RANK, 0)
    for result in merged:
        counts[result["status"]] += 1
    summary: dict[str, int] = {
        "total": len(merged),
        **counts,
        "unresolved": sum(n for status, n in counts.items() if status not in RESOLVED),
    }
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
        (Path(record["target"]).name, entry) for record in records for entry in record["not_zapped"]
    ]
    unmutated = [
        Path(record["target"]).name for record in records if record["summary"].get("total") == 0
    ]
    if rows:
        lines += ["| Module | Line | Operator | Change | Status |", "|---|---|---|---|---|"]
        lines += [
            f"| {module} | {entry['line_number']} | {_cell(entry['operator'])} | "
            f"{_cell(entry['description'])} | {entry['status']} |"
            for module, entry in rows
        ]
    elif not unmutated:
        lines.append("No surviving mutants.")
    if unmutated:
        # A target that was never mutated has no survivors to list, which is not a clean sweep.
        if rows:
            lines.append("")
        lines.append(f"Not mutated (0 mutants): {', '.join(f'`{name}`' for name in unmutated)}.")
    names = ", ".join(f"`{Path(record['target']).name}`" for record in records) or "none yet"
    lines += ["", f"Targets recorded: {names}."]
    return "\n".join(lines) + "\n"


def write_survivors_table(evidence_dir: Path) -> Path:
    """Regenerate ``survivors.md`` from every evidence file in ``evidence_dir``."""
    records = [
        json.loads(path.read_text(encoding="utf-8")) for path in sorted(evidence_dir.glob("*.json"))
    ]
    evidence_dir.mkdir(parents=True, exist_ok=True)
    path = evidence_dir / "survivors.md"
    path.write_text(render_survivors_table(records), encoding="utf-8", newline="\n")
    return path


def run_target(target: str, subset: Sequence[str]) -> int:
    """Mutate one target against its pinned subset.

    Returns 0 when it passes, 1 when mutants survived (or none existed), and ``GATE_ERROR``
    when no trustworthy verdict could be reached, in which case the target's evidence file
    is left exactly as the last good run wrote it.
    """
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
        return GATE_ERROR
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
    # A target named twice would run (slowly) twice; keep the first mention's order.
    requested = list(dict.fromkeys(argv)) or [target for target, _ in TARGETS]
    unknown = [target for target in requested if target not in pinned]
    if unknown:
        print(
            f"unknown target(s): {' '.join(unknown)}; choose from: {' '.join(pinned)}",
            file=sys.stderr,
        )
        return 2
    results = {target: run_target(target, pinned[target]) for target in requested}
    errored = [target for target, code in results.items() if code == GATE_ERROR]
    failed = [target for target, code in results.items() if code not in (0, GATE_ERROR)]
    if errored:
        # The errored target's evidence file is from an earlier run: a table built from it
        # would present old results as this run's.
        print("survivors table not regenerated: a target could not be judged", file=sys.stderr)
    else:
        table = write_survivors_table(EVIDENCE_DIR)
        print(f"survivors table: {table.relative_to(REPO_ROOT).as_posix()}")
    if errored:
        print(
            f"GATE ERROR - {len(errored)} target(s) could not be judged: {' '.join(errored)}",
            file=sys.stderr,
        )
    if failed:
        print(f"GATE FAILED - {len(failed)} target(s): {' '.join(failed)}", file=sys.stderr)
    if errored:
        return EXIT_GATE_ERROR
    if failed:
        return 1
    print(f"GATE PASSED - {len(requested)} target(s), every mutant zapped or pardoned")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
