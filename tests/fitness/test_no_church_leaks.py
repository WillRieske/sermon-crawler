"""Extension spec section 8.2: no tracked file names a configured church, outside the baseline."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
GUARD_PATH = ROOT / "scripts" / "leak_guard.py"


def _load_guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("leak_guard", GUARD_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses looks its module up by name
    spec.loader.exec_module(module)
    return module


guard = _load_guard()

CONFIG = (
    "[churches.grace-fellowship]\n"
    'name = "Grace Fellowship"\n'
    'url = "https://www.gracefellowship.example.org"\n'
    'adapter = "loud-wordpress"\n'
)
NEEDLES = guard.needles(CONFIG)
_ALLOWED = guard.fingerprint("grace_fellowship")


def test_needles_are_the_slug_name_and_host_in_every_joining() -> None:
    assert (
        frozenset(
            {
                "grace-fellowship",
                "grace_fellowship",
                "grace fellowship",
                "gracefellowship",
                "gracefellowship.example.org",
            }
        )
        == NEEDLES
    )


def test_matching_ignores_case() -> None:
    assert guard.hits("See GRACEFELLOWSHIP.EXAMPLE.ORG", NEEDLES) == [
        "gracefellowship",
        "gracefellowship.example.org",
    ]


def test_a_hit_in_a_path_or_in_content_is_found(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text("We visited Grace Fellowship.", encoding="utf-8")
    (tmp_path / "grace_fellowship").mkdir()
    (tmp_path / "grace_fellowship" / "page.html").write_text("<p>nothing</p>", encoding="utf-8")
    (tmp_path / "clean.txt").write_text("nothing here", encoding="utf-8")
    paths = ["notes.md", "grace_fellowship/page.html", "clean.txt"]
    found = guard.scan(paths, tmp_path, NEEDLES)
    assert [finding.path for finding in found] == ["notes.md", "grace_fellowship/page.html"]


def test_a_tracked_file_deleted_from_the_working_tree_is_checked_by_path_only(
    tmp_path: Path,
) -> None:
    assert guard.scan(["gone.txt"], tmp_path, NEEDLES) == []


def _allow(*paths: str) -> dict[str, frozenset[str]]:
    return {path: frozenset({guard.fingerprint("grace-fellowship")}) for path in paths}


def test_a_hit_outside_the_baseline_is_a_leak(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("grace-fellowship", encoding="utf-8")
    report = guard.check(["a.md"], tmp_path, NEEDLES, {}, full=True)
    assert [finding.path for finding in report.leaks] == ["a.md"]


def test_a_baseline_entry_without_a_hit_is_stale_so_the_baseline_only_shrinks(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.md").write_text("grace-fellowship", encoding="utf-8")
    (tmp_path / "b.md").write_text("clean now", encoding="utf-8")
    report = guard.check(["a.md", "b.md"], tmp_path, NEEDLES, _allow("a.md", "b.md"), full=True)
    assert report.leaks == ()
    assert report.stale == ("b.md",)


def test_checking_only_some_files_reports_no_stale_entries(tmp_path: Path) -> None:
    (tmp_path / "b.md").write_text("clean", encoding="utf-8")
    report = guard.check(["b.md"], tmp_path, NEEDLES, _allow("a.md"), full=False)
    assert report == guard.Report(leaks=(), stale=())


def test_the_baseline_entry_lines_are_not_scanned_but_its_comments_are(tmp_path: Path) -> None:
    baseline = tmp_path / guard.BASELINE_ENTRY
    baseline.parent.mkdir(parents=True)
    baseline.write_text("grace_fellowship/page.html\n", encoding="utf-8")
    clean = guard.check([guard.BASELINE_ENTRY], tmp_path, NEEDLES, {}, full=True)
    assert clean == guard.Report(leaks=(), stale=())
    baseline.write_text("# see Grace Fellowship\n", encoding="utf-8")
    [leak] = guard.check([guard.BASELINE_ENTRY], tmp_path, NEEDLES, {}, full=True).leaks
    assert leak.path == guard.BASELINE_ENTRY


def test_a_baselined_file_that_gains_a_second_needle_is_a_leak(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("grace fellowship and hope chapel", encoding="utf-8")
    needles = NEEDLES | guard.needles('[churches.hope]\nname = "Hope Chapel"\n')
    baseline = {"a.md": frozenset({guard.fingerprint("grace fellowship")})}
    report = guard.check(["a.md"], tmp_path, needles, baseline, full=False)
    assert [f.path for f in report.leaks] == ["a.md"]


def test_baseline_growth_flags_new_entries_and_widened_needles_only() -> None:
    old = {"a.md": frozenset({"x"}), "b.md": frozenset({"y"}), "legacy.md": frozenset()}
    new = {"a.md": frozenset({"x", "z"}), "b.md": frozenset(), "c.md": frozenset()}
    assert guard.baseline_growth(new, old) == ["a.md", "c.md"]
    assert (
        guard.baseline_growth({"b.md": frozenset({"y"}), "legacy.md": frozenset({"q"})}, old) == []
    )


def test_main_refuses_a_baseline_that_grew_since_head(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git_repo(tmp_path, {"leak.md": "Grace Fellowship", guard.BASELINE_ENTRY: "# none\n"})
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "commit", "-qm", "init"], cwd=tmp_path, check=True)
    (tmp_path / "churches.toml").write_text(CONFIG, encoding="utf-8")
    tag = guard.fingerprint("grace fellowship")
    (tmp_path / guard.BASELINE_ENTRY).write_text(f"leak.md\t{tag}\n", encoding="utf-8")
    assert guard.main([guard.BASELINE_ENTRY], root=tmp_path) == 1
    assert "can only shrink" in capsys.readouterr().out
    assert guard.main([], root=tmp_path) == 1


def test_the_baseline_ignores_comments_and_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / "baseline.txt"
    path.write_text("# why\n\nnotes.md\n", encoding="utf-8")
    assert guard.read_baseline(path) == {"notes.md": frozenset()}


def test_baseline_entries_carry_needle_fingerprints() -> None:
    parsed = guard.parse_baseline("# c\na b.md\tx, y\n")
    assert parsed == {"a b.md": frozenset({"x", "y"})}


@pytest.fixture(autouse=True)
def _clean_env(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unit tests of the guard start without ``CI`` or ``SERMONS_CONFIG``.

    The real check (marked ``local_config``) keeps both: it must skip in CI and honor
    ``SERMONS_CONFIG`` like the hook does.
    """
    if request.node.get_closest_marker("local_config") is not None:
        return
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("SERMONS_CONFIG", raising=False)


def test_main_fails_loudly_without_a_config_outside_ci(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert guard.main(["anything.md"], root=tmp_path) == 1
    assert "NOTHING was checked" in capsys.readouterr().out


def test_main_skips_without_a_config_in_ci(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI", "true")
    assert guard.main(["anything.md"], root=tmp_path) == 0
    assert "no churches.toml" in capsys.readouterr().out


def test_sermons_config_overrides_the_repo_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere.toml"
    elsewhere.write_text(CONFIG, encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "notes.md").write_text("Grace Fellowship", encoding="utf-8")
    monkeypatch.setenv("SERMONS_CONFIG", str(elsewhere))
    assert guard.main(["notes.md"], root=repo) == 1


def test_a_linked_worktree_uses_the_main_checkouts_config(tmp_path: Path) -> None:
    main_repo = tmp_path / "main"
    main_repo.mkdir()
    _git_repo(main_repo, {"README.md": "x"})
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "commit", "-qm", "init"], cwd=main_repo, check=True)
    (main_repo / "churches.toml").write_text(CONFIG, encoding="utf-8")
    linked = tmp_path / "linked"
    subprocess.run(["git", "worktree", "add", "-q", str(linked)], cwd=main_repo, check=True)
    (linked / "notes.md").write_text("Grace Fellowship", encoding="utf-8")
    assert guard.main(["notes.md"], root=linked) == 1


def test_main_fails_on_a_staged_leak_and_names_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "churches.toml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "notes.md").write_text("Grace Fellowship", encoding="utf-8")
    (tmp_path / "clean.md").write_text("clean", encoding="utf-8")
    assert guard.main(["clean.md"], root=tmp_path) == 0
    assert guard.main(["notes.md"], root=tmp_path) == 1
    assert "notes.md" in capsys.readouterr().out


def test_main_fails_cleanly_on_a_churches_toml_that_is_not_valid_toml(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "churches.toml").write_text("[churches.grace\nname = ", encoding="utf-8")
    assert guard.main(["clean.md"], root=tmp_path) == 1
    assert "not valid TOML" in capsys.readouterr().out


def test_main_fails_cleanly_on_a_churches_toml_that_is_not_utf8(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "churches.toml").write_bytes(b'[churches.grace]\nname = "Gr\xe2ce"\n')
    assert guard.main(["clean.md"], root=tmp_path) == 1
    assert "not UTF-8" in capsys.readouterr().out


def test_every_configured_church_contributes_needles() -> None:
    config = CONFIG + (
        "\n[churches.hope]\n"
        'name = "Hope Chapel"\n'
        'url = "https://hopechapel.example.net"\n'
        'adapter = "loud-wordpress"\n'
    )
    found = guard.needles(config)
    assert found > NEEDLES
    assert {"hope", "hope chapel", "hopechapel", "hopechapel.example.net"} <= found


def test_a_single_word_slug_is_one_needle_in_every_joining() -> None:
    found = guard.needles('[churches.hope]\nname = "Hope"\n')
    assert found == frozenset({"hope"})


def test_a_punctuated_name_matches_literally_and_with_its_punctuation_dropped() -> None:
    found = guard.needles('[churches.st-marks]\nname = "St. Mark\u2019s  Church & Chapel"\n')
    assert {
        "st. mark\u2019s church & chapel",
        "st marks church chapel",
        "stmarkschurchchapel",
        "st-marks-church-chapel",
        "st_marks_church_chapel",
    } <= found
    assert "st marks church chapel" in guard.hits("Notes from St Marks Church Chapel", found)


def test_a_camel_joined_name_in_content_is_found(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text("Imported from GraceFellowship last week.", encoding="utf-8")
    [finding] = guard.scan(["notes.md"], tmp_path, NEEDLES)
    assert finding.needles == ("gracefellowship",)


def _git_repo(root: Path, files: dict[str, str]) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "--", *files], cwd=root, check=True)


def test_main_without_arguments_checks_every_tracked_file_and_the_baseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git_repo(
        tmp_path,
        {
            "leak.md": "Grace Fellowship",
            "allowed.md": "grace_fellowship",
            "cleaned.md": "nothing now",
            "clean.md": "nothing",
            guard.BASELINE_ENTRY: f"allowed.md\t{_ALLOWED}\ncleaned.md\t{_ALLOWED}\n",
        },
    )
    (tmp_path / "churches.toml").write_text(CONFIG, encoding="utf-8")  # untracked, as in a repo
    assert guard.main([], root=tmp_path) == 1
    out = capsys.readouterr().out.splitlines()
    assert out == [
        "leak.md: names grace fellowship",
        f"cleaned.md: no longer names a church; remove it from {guard.BASELINE_ENTRY}",
    ]


def test_main_without_arguments_passes_when_only_baselined_files_hit(tmp_path: Path) -> None:
    _git_repo(
        tmp_path,
        {
            "allowed.md": "grace_fellowship",
            "clean.md": "nothing",
            guard.BASELINE_ENTRY: f"allowed.md\t{_ALLOWED}\n",
        },
    )
    (tmp_path / "churches.toml").write_text(CONFIG, encoding="utf-8")
    assert guard.main([], root=tmp_path) == 0


def test_needles_are_empty_without_a_churches_table() -> None:
    assert guard.needles('title = "nothing configured"\n') == frozenset()


@pytest.mark.parametrize(
    "rendering",
    [
        "Grace\nFellowship",
        "Grace \t  Fellowship",
        "Grace\u00a0Fellowship",
        "Grace%20Fellowship",
        "Grace+Fellowship",
        "Grace&nbsp;Fellowship",
        "&#71;race Fellowship",
        "Grace &amp; Fellowship",
        "\uff27race Fellowship",
        "Gra\u200dce Fell\u00adowship",
        "GRACE FELLOWSHIP",
        "Gra\u0301ce Fellowship",
    ],
)
def test_ordinary_renderings_of_a_name_are_still_found(rendering: str) -> None:
    assert "grace fellowship" in guard.hits(f"notes: {rendering} again", NEEDLES)


def test_an_apostrophe_in_any_form_still_matches() -> None:
    found = guard.needles('[churches.st-marks]\nname = "St. Mark\'s Church"\n')
    for apostrophe in ("'", "\u2019", "&#39;", "&#8217;", "%27", ""):
        assert guard.hits(f"St. Mark{apostrophe}s Church", found), apostrophe


def test_hyphen_and_underscore_joinings_are_not_reported_for_spaced_text() -> None:
    assert guard.hits("Grace Fellowship", NEEDLES) == ["grace fellowship"]


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be", "utf-32"])
def test_utf16_and_utf32_text_is_decoded_before_matching(tmp_path: Path, encoding: str) -> None:
    (tmp_path / "notes.txt").write_bytes("We visited Grace Fellowship".encode(encoding))
    [finding] = guard.scan(["notes.txt"], tmp_path, NEEDLES)
    assert finding.needles == ("grace fellowship",)


def test_plain_utf8_with_a_stray_nul_is_still_utf8() -> None:
    assert guard.decode_text(b"Grace Fellowship\x00 and more plain text here") == (
        "Grace Fellowship\x00 and more plain text here"
    )


def test_a_trailing_dot_or_idn_host_still_matches_its_plain_and_punycode_forms() -> None:
    dotted = guard.needles('[churches.x]\nname = "X"\nurl = "https://grace.example.org./"\n')
    assert "grace.example.org" in dotted
    idn = guard.needles('[churches.x]\nname = "X"\nurl = "https://b\u00fccher.example.org"\n')
    assert "xn--bcher-kva.example.org" in idn
    assert "xn--bcher-kva.example.org" in guard.hits("see xn--bcher-kva.example.org", idn)


def test_a_baselined_pair_of_spaced_and_hyphenated_needles_counts_as_one_church(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.md").write_text("grace_fellowship and Grace Fellowship", encoding="utf-8")
    baseline = {"a.md": frozenset({guard.fingerprint("grace_fellowship")})}
    report = guard.check(["a.md"], tmp_path, NEEDLES, baseline, full=False)
    assert report.leaks == ()


def test_main_fails_when_only_a_baseline_entry_is_stale(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git_repo(
        tmp_path,
        {"clean.md": "nothing", guard.BASELINE_ENTRY: f"clean.md\t{_ALLOWED}\n"},
    )
    (tmp_path / "churches.toml").write_text(CONFIG, encoding="utf-8")
    assert guard.main([], root=tmp_path) == 1
    assert "no longer names a church" in capsys.readouterr().out


@pytest.mark.parametrize("shape", ["churches = [1, 2]", 'churches = "x"', "[[churches]]\nname = 1"])
def test_unrecognizable_church_shapes_yield_no_needles_and_main_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], shape: str
) -> None:
    assert guard.needles(shape) == frozenset()
    (tmp_path / "churches.toml").write_text(shape, encoding="utf-8")
    assert guard.main(["a.md"], root=tmp_path) == 1
    assert "names no churches" in capsys.readouterr().out


def test_a_church_entry_that_is_not_a_table_still_contributes_its_slug() -> None:
    assert guard.needles("[churches]\ngrace = 3\n") == frozenset({"grace"})


def test_a_config_with_a_byte_order_mark_is_read(tmp_path: Path) -> None:
    (tmp_path / "churches.toml").write_bytes(b"\xef\xbb\xbf" + CONFIG.encode("utf-8"))
    (tmp_path / "notes.md").write_text("Grace Fellowship", encoding="utf-8")
    assert guard.main(["notes.md"], root=tmp_path) == 1


@pytest.mark.local_config
def test_no_tracked_file_names_a_configured_church() -> None:
    config = guard.find_config(ROOT)
    if config is None:
        if os.environ.get("CI") == "true":
            pytest.skip("no churches.toml in CI, so there is nothing to find")
        pytest.fail("no churches.toml here or in the main checkout; nothing was checked")
    report = guard.check(
        guard.tracked_files(ROOT),
        ROOT,
        guard.needles(config.read_text(encoding="utf-8-sig")),
        guard.read_baseline(ROOT / guard.BASELINE_ENTRY),
        full=True,
    )
    assert [finding.path for finding in report.leaks] == []
    assert report.stale == ()
