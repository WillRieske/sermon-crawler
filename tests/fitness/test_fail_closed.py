"""The fitness conftest's contract: a skip or xfail fails, except a missing-config skip."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

CONFTEST = Path(__file__).with_name("conftest.py")


@pytest.fixture
def fitness_dir(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makeini(
        "[pytest]\n"
        "asyncio_default_fixture_loop_scope = function\n"
        "markers =\n    local_config: reads churches.toml\n"
    )
    pytester.makeconftest(CONFTEST.read_text(encoding="utf-8"))
    return pytester


def test_a_skipped_fitness_test_fails(fitness_dir: pytest.Pytester) -> None:
    fitness_dir.makepyfile(
        "import pytest\n\ndef test_check():\n    pytest.skip('nothing to check')\n"
    )
    result = fitness_dir.runpytest("-p", "no:randomly", "-p", "no:cacheprovider")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*fitness tests may not be skipped*"])


def test_a_skipped_local_config_test_stays_skipped(fitness_dir: pytest.Pytester) -> None:
    fitness_dir.makepyfile(
        "import pytest\n\n"
        "@pytest.mark.local_config\n"
        "def test_check():\n    pytest.skip('no churches.toml')\n"
    )
    result = fitness_dir.runpytest("-p", "no:randomly", "-p", "no:cacheprovider")
    result.assert_outcomes(skipped=1)


def test_a_local_config_test_may_not_skip_for_any_other_reason(
    fitness_dir: pytest.Pytester,
) -> None:
    fitness_dir.makepyfile(
        "import pytest\n\n"
        "@pytest.mark.local_config\n"
        "def test_check():\n    pytest.skip('flaky today')\n"
    )
    result = fitness_dir.runpytest("-p", "no:randomly", "-p", "no:cacheprovider")
    result.assert_outcomes(failed=1)


def test_an_unmarked_test_may_not_skip_with_the_missing_config_reason(
    fitness_dir: pytest.Pytester,
) -> None:
    fitness_dir.makepyfile(
        "import pytest\n\ndef test_check():\n    pytest.skip('no churches.toml')\n"
    )
    result = fitness_dir.runpytest("-p", "no:randomly", "-p", "no:cacheprovider")
    result.assert_outcomes(failed=1)


@pytest.mark.parametrize("strict", ["True", "False"])
def test_an_xfail_is_a_failure(fitness_dir: pytest.Pytester, strict: str) -> None:
    fitness_dir.makepyfile(
        "import pytest\n\n"
        f"@pytest.mark.xfail(strict={strict})\n"
        "def test_check():\n    assert False\n"
    )
    result = fitness_dir.runpytest("-p", "no:randomly", "-p", "no:cacheprovider")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*fitness tests may not be xfail*"])


def test_an_xpass_is_a_failure(fitness_dir: pytest.Pytester) -> None:
    fitness_dir.makepyfile(
        "import pytest\n\n@pytest.mark.xfail(strict=False)\ndef test_check():\n    pass\n"
    )
    result = fitness_dir.runpytest("-p", "no:randomly", "-p", "no:cacheprovider")
    result.assert_outcomes(failed=1)


@pytest.mark.parametrize(
    "skip",
    [
        "pytest.skip('nothing to check', allow_module_level=True)",
        "pytest.importorskip('no_such_module_zebulon')",
    ],
)
def test_a_module_level_skip_fails(fitness_dir: pytest.Pytester, skip: str) -> None:
    fitness_dir.makepyfile(f"import pytest\n\n{skip}\n\ndef test_check():\n    pass\n")
    result = fitness_dir.runpytest("-p", "no:randomly", "-p", "no:cacheprovider")
    result.assert_outcomes(errors=1)
    assert result.ret != 0
    result.stdout.fnmatch_lines(["*fitness modules may not be skipped*"])
