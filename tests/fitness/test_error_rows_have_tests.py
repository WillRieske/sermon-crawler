"""Spec section 8: every error-handling row in both specs has a test named test_e<N>_...

Covers E1-E55, less the rows of milestones not yet built (``PENDING``).

A row counts for a module-level function or a method of a ``Test*`` class that the gate would
run: not marked ``skip``, ``skipif``, ``xfail`` or ``live`` (the gate runs ``-m "not live"``) by a
decorator, a ``pytestmark`` at module or class level, or an empty literal ``parametrize``, and not
opening with an unconditional ``pytest.skip(...)``. A comment, a docstring, or a function nested
inside another test names a row without testing it. Not modelled: a skip behind a condition at
runtime, and two definitions of one name in a scope (ruff F811 flags the latter).
"""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPECS = (
    ROOT / "docs" / "superpowers" / "specs" / "2026-10-01-sermon-crawler-design.md",
    ROOT / "docs" / "superpowers" / "specs" / "2026-10-02-sermon-crawler-multi-church-design.md",
)
#: Rows whose milestone has not been built yet: Rock RMS E43-E46 and the unknown audio
#: format E51 (M4); podcast RSS E47-E50 and ffmpeg E52-E53 (M5). A milestone removes its rows
#: here when their tests land; the check below fails until it does.
PENDING = frozenset(range(43, 54))

ROW_TEST = re.compile(r"^test_e(\d+)_")
#: Marks under which the test does not run (or asserts nothing); a row they cover is not tested.
NOT_RUNNING = frozenset({"skip", "skipif", "xfail", "live"})

_Def = ast.FunctionDef | ast.AsyncFunctionDef


def spec_rows() -> set[int]:
    rows: set[int] = set()
    for spec in SPECS:
        text = spec.read_text(encoding="utf-8")
        rows |= {int(n) for n in re.findall(r"^\| E(\d+) \|", text, flags=re.MULTILINE)}
    return rows


def _mark_name(node: ast.expr) -> str | None:
    """``skip`` for ``pytest.mark.skip(...)`` and for a bare ``mark.skip``."""
    if isinstance(node, ast.Call):
        node = node.func
    if not isinstance(node, ast.Attribute):
        return None
    owner = node.value
    if isinstance(owner, ast.Attribute) and owner.attr == "mark":
        return node.attr
    if isinstance(owner, ast.Name) and owner.id == "mark":
        return node.attr
    return None


def _is_empty_parametrize(node: ast.expr) -> bool:
    """``parametrize("a", [])``: pytest collects the test as skipped."""
    if not isinstance(node, ast.Call) or _mark_name(node) != "parametrize":
        return False
    values = node.args[1] if len(node.args) > 1 else None
    return isinstance(values, ast.List | ast.Tuple) and not values.elts


def _marks_not_running(decorators: list[ast.expr]) -> bool:
    return any(
        _mark_name(decorator) in NOT_RUNNING or _is_empty_parametrize(decorator)
        for decorator in decorators
    )


def _skips_unconditionally(node: _Def) -> bool:
    """True when the body's first statement is a bare ``pytest.skip(...)`` / ``skip(...)`` call."""
    for stmt in node.body:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue  # the docstring
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            func = stmt.value.func
            return (isinstance(func, ast.Attribute) and func.attr == "skip") or (
                isinstance(func, ast.Name) and func.id == "skip"
            )
        return False
    return False


def _pytestmark_not_running(body: list[ast.stmt]) -> bool:
    """True for ``pytestmark = pytest.mark.skip`` (or a list holding one) in ``body``.

    Handles plain, annotated and augmented assignment, so ``pytestmark: list = [...]`` and
    ``pytestmark += [...]`` count; a later ``pytestmark = []`` cannot cancel an earlier mark.
    """
    for node in body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign | ast.AugAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets):
            continue
        marks = value.elts if isinstance(value, ast.List | ast.Tuple) else [value]
        if any(_mark_name(mark) in NOT_RUNNING for mark in marks):
            return True
    return False


def rows_in_source(source: str) -> set[int]:
    """The E-rows with a collectable test in ``source`` that the gate would run."""
    tree = ast.parse(source)
    if _pytestmark_not_running(tree.body):
        return set()
    found: set[int] = set()

    def collect(body: list[ast.stmt], *, in_class: bool) -> None:
        for node in body:
            if isinstance(node, _Def):
                match = ROW_TEST.match(node.name)
                if (
                    match
                    and not _marks_not_running(node.decorator_list)
                    and not _skips_unconditionally(node)
                ):
                    found.add(int(match.group(1)))
            elif (
                isinstance(node, ast.ClassDef)
                and not in_class  # pytest does not collect a class nested in a class here
                and node.name.startswith("Test")
                and not _marks_not_running(node.decorator_list)
                and not _pytestmark_not_running(node.body)
            ):
                collect(node.body, in_class=True)

    collect(tree.body, in_class=False)
    return found


def rows_with_tests() -> set[int]:
    found: set[int] = set()
    for path in (ROOT / "tests").rglob("test_*.py"):
        found |= rows_in_source(path.read_text(encoding="utf-8"))
    return found


def untested_rows(spec: set[int], pending: frozenset[int], tested: set[int]) -> list[int]:
    """Spec rows that are neither pending nor tested."""
    return sorted(spec - pending - tested)


def landed_pending_rows(pending: frozenset[int], tested: set[int]) -> list[int]:
    """Pending rows that already have a test, so should leave PENDING."""
    return sorted(pending & tested)


def test_the_spec_tables_were_found() -> None:
    assert spec_rows() == set(range(1, 56))


def test_every_error_row_has_a_test() -> None:
    assert untested_rows(spec_rows(), PENDING, rows_with_tests()) == []


def test_no_pending_row_already_has_a_test() -> None:
    """A row whose test has landed must leave PENDING, so the pending list only shrinks."""
    assert landed_pending_rows(PENDING, rows_with_tests()) == []


def test_a_row_neither_pending_nor_tested_is_reported() -> None:
    assert untested_rows({1, 2, 3, 43}, frozenset({43}), {1}) == [2, 3]


def test_a_pending_row_without_a_test_is_not_reported() -> None:
    assert untested_rows({1, 43}, frozenset({43}), {1}) == []


def test_a_pending_row_whose_test_landed_is_reported() -> None:
    assert landed_pending_rows(frozenset({43, 44}), {1, 44}) == [44]


def test_a_module_level_test_counts() -> None:
    assert rows_in_source("async def test_e24_cdx_failure_does_not_submit(): ...\n") == {24}
    assert rows_in_source("def test_e3_x(): ...\n") == {3}


def test_a_method_of_a_test_class_counts() -> None:
    source = "class TestRows:\n    def test_e7_x(self): ...\n"
    assert rows_in_source(source) == {7}


def test_a_comment_or_a_docstring_does_not_count() -> None:
    source = (
        '"""def test_e1_in_a_docstring"""\n'
        "# TODO: def test_e24_later\n"
        'x = "def test_e2_in_a_string"\n'
    )
    assert rows_in_source(source) == set()


def test_a_function_nested_in_a_test_does_not_count() -> None:
    source = "def test_other():\n    def test_e24_nested(): ...\n"
    assert rows_in_source(source) == set()


def test_a_method_of_a_class_pytest_does_not_collect_does_not_count() -> None:
    assert rows_in_source("class Helper:\n    def test_e5_x(self): ...\n") == set()


def test_a_test_marked_to_not_run_does_not_count() -> None:
    for mark in ('skip(reason="flaky")', "skip", 'skipif(True, reason="x")', "xfail"):
        source = f"import pytest\n\n@pytest.mark.{mark}\ndef test_e35_x(): ...\n"
        assert rows_in_source(source) == set(), mark


def test_other_marks_do_not_hide_a_test() -> None:
    source = "import pytest\n\n@pytest.mark.parametrize('a', [1])\ndef test_e8_x(a): ...\n"
    assert rows_in_source(source) == {8}


@pytest.mark.parametrize(
    "source",
    [
        "@pytest.mark.skip\nclass TestRows:\n    def test_e7_x(self): ...\n",
        "pytestmark = pytest.mark.skip\n\ndef test_e9_x(): ...\n",
        "pytestmark = [pytest.mark.xfail]\n\ndef test_e9_x(): ...\n",
        "pytestmark: list = [pytest.mark.skip]\n\ndef test_e9_x(): ...\n",
        "pytestmark = []\npytestmark += [pytest.mark.skip]\n\ndef test_e9_x(): ...\n",
        "class TestRows:\n    pytestmark = pytest.mark.skip\n    def test_e7_x(self): ...\n",
    ],
)
def test_a_skipped_class_or_module_does_not_count(source: str) -> None:
    assert rows_in_source(source) == set()


@pytest.mark.parametrize(
    "source",
    [
        "from pytest import mark\n\n@mark.skip\ndef test_e5_x(): ...\n",
        "import pytest\n\n@pytest.mark.live\ndef test_e5_x(): ...\n",
        "pytestmark = pytest.mark.live\n\ndef test_e5_x(): ...\n",
        "import pytest\n\n@pytest.mark.parametrize('a', [])\ndef test_e5_x(a): ...\n",
        'import pytest\n\ndef test_e5_x():\n    """doc"""\n    pytest.skip(\'later\')\n',
    ],
)
def test_other_spellings_that_stop_a_test_running_do_not_count(source: str) -> None:
    assert rows_in_source(source) == set()


def test_a_skip_after_the_first_statement_is_conditional_so_it_counts() -> None:
    source = "def test_e5_x():\n    if cond:\n        pytest.skip('x')\n"
    assert rows_in_source(source) == {5}


def test_a_class_nested_in_a_test_class_does_not_count() -> None:
    source = "class TestOuter:\n    class TestInner:\n        def test_e6_x(self): ...\n"
    assert rows_in_source(source) == set()


def test_rows_with_tests_walks_the_tests_tree() -> None:
    assert 1 in rows_with_tests()
