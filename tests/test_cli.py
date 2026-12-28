import datetime as dt
import re
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import structlog
from pydantic import BaseModel

from sermon_crawler import cli
from sermon_crawler.app.add import AddRequest
from sermon_crawler.app.context import Deps, ExitCode, FetchOptions
from sermon_crawler.archive.credentials import IaKeys
from sermon_crawler.archive.wayback import Wayback
from sermon_crawler.clock import Clock
from sermon_crawler.config import HTTP_TIMEOUT_SECONDS, USER_AGENT, WAYBACK_TIMEOUT_SECONDS
from sermon_crawler.domain.bible import Book
from sermon_crawler.domain.church import Church
from sermon_crawler.domain.filters import SermonFilter
from sermon_crawler.sources.church_config import ConfiguredChurch
from sermon_crawler.sources.loud.options import LoudOptions
from sermon_crawler.sources.protocol import (
    Adapter,
    Detection,
    Homepage,
    NotDetected,
    SermonSource,
)
from tests.factories import CHURCH
from tests.fakes import FakeSource

pytestmark = pytest.mark.usefixtures("restore_logging")

SECRET = "s3cr3t-value"
CONFIG = (
    "[churches.grace-fellowship]\n"
    'name = "Grace Fellowship"\n'
    'url = "https://grace.example.org"\n'
    'adapter = "loud-wordpress"\n'
)


def configured(
    make_source: Callable[[Church, httpx.AsyncClient, Clock], SermonSource],
) -> ConfiguredChurch:
    """CHURCH on a stand-in adapter whose source is whatever ``make_source`` builds."""

    async def detect(
        homepage: Homepage, client: httpx.AsyncClient, clock: Clock
    ) -> Detection | NotDetected:
        return NotDetected("fake", "never used")

    def build(
        church: Church, options: BaseModel, client: httpx.AsyncClient, clock: Clock
    ) -> SermonSource:
        return make_source(church, client, clock)

    adapter = Adapter(name="fake", options_model=LoudOptions, detect=detect, make_source=build)
    return ConfiguredChurch(CHURCH, adapter, LoudOptions())


@pytest.fixture(autouse=True)
def no_ia_keys(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keys and churches.toml from the developer's environment must not reach these tests."""
    monkeypatch.delenv("IA_ACCESS_KEY", raising=False)
    monkeypatch.delenv("IA_SECRET_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "churches.toml").write_text(CONFIG, encoding="utf-8")


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> list[FetchOptions]:
    seen: list[FetchOptions] = []

    async def fake_fetch(options: FetchOptions, church: ConfiguredChurch) -> ExitCode:
        seen.append(options)
        return ExitCode.OK

    monkeypatch.setattr(cli, "_fetch", fake_fetch)
    return seen


def test_churches_lists_each_church_with_its_adapter(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["churches"]) == 0
    out = capsys.readouterr().out
    assert "grace-fellowship\tGrace Fellowship\thttps://grace.example.org\tloud-wordpress" in out


ROCK_CONFIG = (
    CONFIG + "\n[churches.grace-fellowship-2]\n"
    'name = "Grace Fellowship 2"\n'
    'url = "https://grace2.example.org"\n'
    'adapter = "rock-rms"\n'
)


def test_a_configured_rock_church_leaves_the_other_churches_fetchable(
    captured: list[FetchOptions],
) -> None:
    Path("churches.toml").write_text(ROCK_CONFIG, encoding="utf-8")
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 0
    [options] = captured
    assert options.church.slug == "grace-fellowship"


def test_e55_fetching_a_church_whose_adapter_is_not_built_exits_2_naming_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ran: list[Deps] = []

    async def fake_run_fetch(options: FetchOptions, deps: Deps, out: object) -> ExitCode:
        ran.append(deps)
        return ExitCode.OK

    monkeypatch.setattr(cli, "run_fetch", fake_run_fetch)
    Path("churches.toml").write_text(ROCK_CONFIG, encoding="utf-8")
    assert cli.main(["fetch", "--church", "grace-fellowship-2"]) == 2
    err = capsys.readouterr().err
    assert "error: grace-fellowship-2: the rock-rms adapter" in err
    assert "M4" in err
    assert "Traceback" not in err
    assert ran == []


def test_fetch_turns_flags_into_options(captured: list[FetchOptions], tmp_path: Path) -> None:
    argv = [
        "fetch", "--church", "grace-fellowship",
        "--from", "2024-01-01", "--to", "2024-06-30",
        "--speaker", "bob", "--series", "genesis",
        "--book", "luke", "--book", "1 cor",
        "--out", str(tmp_path), "--refresh", "--dry-run", "--index",
    ]  # fmt: skip
    assert cli.main(argv) == 0
    [options] = captured
    assert options.church.slug == "grace-fellowship"
    assert options.sermon_filter == SermonFilter(
        date_from=dt.date(2024, 1, 1),
        date_to=dt.date(2024, 6, 30),
        speakers=("bob",),
        series=("genesis",),
        books=frozenset({Book.LUKE, Book.FIRST_CORINTHIANS}),
    )
    assert (options.out_dir, options.refresh, options.dry_run, options.index) == (
        tmp_path,
        True,
        True,
        True,
    )


def test_defaults(captured: list[FetchOptions]) -> None:
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 0
    [options] = captured
    assert options.sermon_filter == SermonFilter()
    assert options.out_dir == Path("sermons")
    assert (options.refresh, options.dry_run, options.index) == (False, False, False)


@pytest.mark.parametrize(
    "argv",
    [
        ["fetch"],
        ["fetch", "--church", "grace-fellowship", "--book", "Hezekiah"],
        ["fetch", "--church", "grace-fellowship", "--from", "2024-13-01"],
        ["fetch", "--church", "grace-fellowship", "--from", "2024-06-30", "--to", "2024-01-01"],
    ],
)
def test_e1_bad_arguments_exit_2_before_any_network_call(
    argv: list[str], captured: list[FetchOptions]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(argv)
    assert exit_info.value.code == 2
    assert captured == []


def test_filter_terms_are_trimmed(captured: list[FetchOptions]) -> None:
    argv = [
        "fetch",
        "--church",
        "grace-fellowship",
        "--speaker",
        " bob ",
        "--series",
        "genesis\t",
    ]
    assert cli.main(argv) == 0
    [options] = captured
    assert options.sermon_filter == SermonFilter(speakers=("bob",), series=("genesis",))


@pytest.mark.parametrize(
    ("flag", "value"), [("--speaker", ""), ("--speaker", "   "), ("--series", "\t")]
)
def test_e1_a_blank_filter_term_exits_2_naming_the_flag(
    flag: str, value: str, captured: list[FetchOptions], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["fetch", "--church", "grace-fellowship", flag, value])
    assert exit_info.value.code == 2
    assert f"{flag} needs a non-blank value" in capsys.readouterr().err
    assert captured == []


def test_ctrl_c_exits_130(monkeypatch: pytest.MonkeyPatch) -> None:
    async def interrupted(options: FetchOptions, church: ConfiguredChurch) -> ExitCode:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_fetch", interrupted)
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 130


def test_an_unexpected_error_is_logged_and_exits_with_the_errors_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def crashed(options: FetchOptions, church: ConfiguredChurch) -> ExitCode:
        raise RuntimeError("boom")

    monkeypatch.setattr(cli, "_fetch", crashed)
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == int(ExitCode.ERRORS)
    err = capsys.readouterr().err
    assert "error: RuntimeError: boom" in err.splitlines()[-1]
    assert "Traceback" in err  # the logged exception carries its traceback


def test_a_system_exit_from_the_run_passes_through(monkeypatch: pytest.MonkeyPatch) -> None:
    async def quits(options: FetchOptions, church: ConfiguredChurch) -> ExitCode:
        raise SystemExit(3)

    monkeypatch.setattr(cli, "_fetch", quits)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["fetch", "--church", "grace-fellowship"])
    assert exit_info.value.code == 3


def test_configure_logging_sends_info_events_to_stderr_and_drops_debug(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli.configure_logging()
    log = structlog.get_logger("test")
    log.debug("too.quiet")
    log.info("hello.stderr", detail="x")
    captured = capsys.readouterr()
    assert "hello.stderr" in captured.err
    assert "detail" in captured.err
    assert "too.quiet" not in captured.err
    assert "hello.stderr" not in captured.out


async def test_fetch_builds_exactly_one_source_and_shares_it_through_deps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = FakeSource([])
    built: list[tuple[Church, httpx.AsyncClient, Clock]] = []
    ran: list[Deps] = []

    def fake_make_source(church: Church, client: httpx.AsyncClient, clock: Clock) -> SermonSource:
        built.append((church, client, clock))
        return source

    async def fake_run_fetch(options: FetchOptions, deps: Deps, out: object) -> ExitCode:
        ran.append(deps)
        return ExitCode.OK

    monkeypatch.setattr(cli, "run_fetch", fake_run_fetch)
    assert (
        await cli._fetch(FetchOptions(church=CHURCH), configured(fake_make_source)) is ExitCode.OK
    )
    [(church, client, clock)] = built
    [deps] = ran
    assert church == CHURCH
    assert deps.source is source
    assert deps.client is client
    assert deps.clock is clock


async def test_fetch_sends_the_ordinary_browser_user_agent_on_the_shared_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    def fake_make_source(church: Church, client: httpx.AsyncClient, clock: Clock) -> SermonSource:
        seen.append(client.headers["User-Agent"])
        return FakeSource([])

    async def fake_run_fetch(options: FetchOptions, deps: Deps, out: object) -> ExitCode:
        return ExitCode.OK

    monkeypatch.setattr(cli, "run_fetch", fake_run_fetch)
    await cli._fetch(FetchOptions(church=CHURCH), configured(fake_make_source))
    assert seen == [USER_AGENT]
    assert "sermon-crawler" not in USER_AGENT
    assert not re.search(r"(Chrome|Safari|Firefox)/", USER_AGENT)


def test_archiving_is_on_by_default(captured: list[FetchOptions]) -> None:
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 0
    [options] = captured
    assert (options.archive, options.archive_only, options.ia_keys) == (True, False, None)


def test_no_archive_turns_archiving_off(captured: list[FetchOptions]) -> None:
    assert cli.main(["fetch", "--church", "grace-fellowship", "--no-archive"]) == 0
    [options] = captured
    assert options.archive is False


@pytest.mark.parametrize(
    ("flags", "archive"), [(["--index"], True), (["--index", "--no-archive"], False)]
)
def test_index_and_archiving_are_independent(
    flags: list[str], archive: bool, captured: list[FetchOptions]
) -> None:
    assert cli.main(["fetch", "--church", "grace-fellowship", *flags]) == 0
    [options] = captured
    assert (options.index, options.archive, options.archive_only) == (True, archive, False)


def test_archive_only_archives_and_does_nothing_else(captured: list[FetchOptions]) -> None:
    assert cli.main(["fetch", "--church", "grace-fellowship", "--archive-only"]) == 0
    [options] = captured
    assert (options.archive, options.archive_only, options.index) == (True, True, False)


def test_keys_come_from_the_environment(
    captured: list[FetchOptions], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IA_ACCESS_KEY", "acc355")
    monkeypatch.setenv("IA_SECRET_KEY", SECRET)
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 0
    assert captured[0].ia_keys == IaKeys("acc355", SECRET)


def test_keys_come_from_a_dotenv_file_in_the_working_directory(
    captured: list[FetchOptions], tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text(
        f"IA_ACCESS_KEY=acc355\nIA_SECRET_KEY={SECRET}\n", encoding="utf-8"
    )
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 0
    assert captured[0].ia_keys == IaKeys("acc355", SECRET)


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (["--index", "--archive-only"], "--archive-only cannot be combined with --index"),
        (["--archive-only", "--no-archive"], "--archive-only with --no-archive leaves nothing"),
    ],
)
def test_e1_conflicting_archive_flags_exit_2(
    flags: list[str],
    message: str,
    captured: list[FetchOptions],
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["fetch", "--church", "grace-fellowship", *flags])
    assert exit_info.value.code == 2
    assert captured == []
    assert message in capsys.readouterr().err


def test_e1_exactly_one_ia_key_exits_2_before_any_network_call(
    captured: list[FetchOptions],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("IA_ACCESS_KEY", "acc355")
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["fetch", "--church", "grace-fellowship"])
    assert exit_info.value.code == 2
    assert captured == []
    assert "IA_SECRET_KEY is not" in capsys.readouterr().err


async def test_fetch_builds_a_wayback_only_when_archiving(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[Deps] = []

    def fake_make_source(church: Church, client: httpx.AsyncClient, clock: Clock) -> SermonSource:
        return FakeSource([])

    async def fake_run_fetch(options: FetchOptions, deps: Deps, out: object) -> ExitCode:
        ran.append(deps)
        return ExitCode.OK

    monkeypatch.setattr(cli, "run_fetch", fake_run_fetch)
    await cli._fetch(FetchOptions(church=CHURCH), configured(fake_make_source))
    keys = IaKeys("acc355", SECRET)
    await cli._fetch(
        FetchOptions(church=CHURCH, archive=True, ia_keys=keys), configured(fake_make_source)
    )
    await cli._fetch(FetchOptions(church=CHURCH, archive=True), configured(fake_make_source))
    without, with_keys, anonymous = ran
    assert without.wayback is None
    assert isinstance(with_keys.wayback, Wayback)
    assert with_keys.wayback.authenticated is True
    assert isinstance(anonymous.wayback, Wayback)
    assert anonymous.wayback.authenticated is False


def test_options_never_show_the_ia_secret() -> None:
    options = FetchOptions(church=CHURCH, ia_keys=IaKeys("acc355", SECRET))
    assert SECRET not in repr(options)


async def test_fetch_gives_the_wayback_its_own_slower_client_without_the_keys_on_the_church_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[httpx.AsyncClient] = []
    real_client = cli._client

    def recording_client(timeout: float) -> httpx.AsyncClient:
        client = real_client(timeout)
        built.append(client)
        return client

    ran: list[Deps] = []

    def fake_make_source(church: Church, client: httpx.AsyncClient, clock: Clock) -> SermonSource:
        return FakeSource([])

    async def fake_run_fetch(options: FetchOptions, deps: Deps, out: object) -> ExitCode:
        ran.append(deps)
        return ExitCode.OK

    monkeypatch.setattr(cli, "_client", recording_client)
    monkeypatch.setattr(cli, "run_fetch", fake_run_fetch)
    keys = IaKeys("acc355", SECRET)
    await cli._fetch(
        FetchOptions(church=CHURCH, archive=True, ia_keys=keys), configured(fake_make_source)
    )
    church_client, archive_client = built
    [deps] = ran
    assert deps.client is church_client
    assert isinstance(deps.wayback, Wayback)
    assert deps.wayback._client is archive_client
    assert church_client is not archive_client
    assert church_client.timeout == httpx.Timeout(HTTP_TIMEOUT_SECONDS)
    assert archive_client.timeout == httpx.Timeout(WAYBACK_TIMEOUT_SECONDS)
    assert WAYBACK_TIMEOUT_SECONDS == 120.0
    assert "authorization" not in church_client.headers
    assert SECRET not in repr(dict(church_client.headers))


def test_e1_an_unreadable_dotenv_exits_2_without_leaking_it(
    captured: list[FetchOptions],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / ".env").write_bytes(b"IA_SECRET_KEY=" + SECRET.encode() + b"\xff\n")
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["fetch", "--church", "grace-fellowship"])
    assert exit_info.value.code == 2
    assert captured == []
    err = capsys.readouterr().err
    assert "cannot read" in err
    assert SECRET not in err


def test_two_steps_crashing_together_are_each_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def crashed(options: FetchOptions, church: ConfiguredChurch) -> ExitCode:
        raise ExceptionGroup("unhandled errors in a TaskGroup", [RuntimeError("a"), OSError("b")])

    monkeypatch.setattr(cli, "_fetch", crashed)
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == int(ExitCode.ERRORS)
    lines = capsys.readouterr().err.splitlines()
    assert "error: RuntimeError: a" in lines
    assert "error: OSError: b" in lines
    assert not any("ExceptionGroup" in line and line.startswith("error:") for line in lines)


def test_a_nested_group_of_crashes_is_reported_leaf_by_leaf(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def crashed(options: FetchOptions, church: ConfiguredChurch) -> ExitCode:
        inner = ExceptionGroup("inner", [OSError("b"), ValueError("c")])
        raise ExceptionGroup("outer", [RuntimeError("a"), inner])

    monkeypatch.setattr(cli, "_fetch", crashed)
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == int(ExitCode.ERRORS)
    lines = capsys.readouterr().err.splitlines()
    for leaf in ("RuntimeError: a", "OSError: b", "ValueError: c"):
        assert f"error: {leaf}" in lines


@pytest.mark.parametrize("secret", ["top\nsecret", "top secret"])
def test_e1_a_malformed_ia_key_exits_2_without_quoting_it(
    captured: list[FetchOptions],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    secret: str,
) -> None:
    monkeypatch.setenv("IA_ACCESS_KEY", "acc355")
    monkeypatch.setenv("IA_SECRET_KEY", secret)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["fetch", "--church", "grace-fellowship"])
    assert exit_info.value.code == 2
    assert captured == []
    err = capsys.readouterr().err
    assert "IA_SECRET_KEY holds" in err
    assert "secret" not in err.replace("IA_SECRET_KEY", "")


GRACE = (
    "[churches.grace-fellowship]\n"
    'name = "Grace Fellowship"\n'
    'url = "https://grace.example.org"\n'
    'adapter = "loud-wordpress"\n'
)


def test_config_comes_from_the_file_config_names(
    captured: list[FetchOptions], tmp_path: Path
) -> None:
    other = tmp_path / "other.toml"
    other.write_text(GRACE, encoding="utf-8")
    assert cli.main(["--config", str(other), "fetch", "--church", "grace-fellowship"]) == 0
    [options] = captured
    assert options.church.name == "Grace Fellowship"


def test_churches_with_none_configured_points_at_sermons_add(
    capsys: pytest.CaptureFixture[str],
) -> None:
    Path("churches.toml").write_text("", encoding="utf-8")
    assert cli.main(["churches"]) == 0
    assert "sermons add <url>" in capsys.readouterr().out


def test_e36_a_missing_church_config_exits_2_naming_both_remedies(
    captured: list[FetchOptions], capsys: pytest.CaptureFixture[str]
) -> None:
    Path("churches.toml").unlink()
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 2
    err = capsys.readouterr().err
    assert "churches.example.toml" in err
    assert "sermons add <url>" in err
    assert captured == []


def test_e37_an_invalid_church_config_exits_2_naming_the_field(
    captured: list[FetchOptions], capsys: pytest.CaptureFixture[str]
) -> None:
    Path("churches.toml").write_text(CONFIG + 'colour = "blue"\n', encoding="utf-8")
    assert cli.main(["fetch", "--church", "grace-fellowship"]) == 2
    assert "churches.grace-fellowship.colour" in capsys.readouterr().err
    assert captured == []


def test_e38_an_unknown_church_exits_2_listing_the_configured_ones(
    captured: list[FetchOptions], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["fetch", "--church", "nowhere"])
    assert caught.value.code == 2
    assert "configured: grace-fellowship" in capsys.readouterr().err
    assert captured == []


def test_e38_with_no_churches_configured_points_at_sermons_add(
    captured: list[FetchOptions], capsys: pytest.CaptureFixture[str]
) -> None:
    Path("churches.toml").write_text("", encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        cli.main(["fetch", "--church", "grace-fellowship"])
    assert caught.value.code == 2
    assert "sermons add <url>" in capsys.readouterr().err


@pytest.fixture
def add_requests(monkeypatch: pytest.MonkeyPatch) -> list[AddRequest]:
    seen: list[AddRequest] = []

    async def fake_add(request: AddRequest) -> ExitCode:
        seen.append(request)
        return ExitCode.OK

    monkeypatch.setattr(cli, "_add", fake_add)
    return seen


def test_add_turns_flags_into_a_request(add_requests: list[AddRequest], tmp_path: Path) -> None:
    other = tmp_path / "x.toml"
    argv = [
        "--config", str(other), "add", "grace.example.org",
        "--slug", "grace", "--name", "Grace", "--dry-run",
    ]  # fmt: skip
    assert cli.main(argv) == 0
    assert add_requests == [
        AddRequest(
            url="grace.example.org", config_path=other, slug="grace", name="Grace", dry_run=True
        )
    ]


def test_add_works_without_a_church_config(add_requests: list[AddRequest]) -> None:
    Path("churches.toml").unlink()
    assert cli.main(["add", "grace.example.org"]) == 0
    assert add_requests[0].config_path == Path("churches.toml")


def test_add_returns_its_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fails(request: AddRequest) -> ExitCode:
        return ExitCode.ERRORS

    monkeypatch.setattr(cli, "_add", fails)
    assert cli.main(["add", "grace.example.org"]) == int(ExitCode.ERRORS)


def test_add_ctrl_c_exits_130(monkeypatch: pytest.MonkeyPatch) -> None:
    async def interrupted(request: AddRequest) -> ExitCode:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_add", interrupted)
    assert cli.main(["add", "grace.example.org"]) == 130


def test_add_reports_an_unexpected_failure_instead_of_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def crashes(request: AddRequest) -> ExitCode:
        raise PermissionError("churches.toml is open in another program")

    monkeypatch.setattr(cli, "_add", crashes)
    assert cli.main(["add", "grace.example.org"]) == int(ExitCode.ERRORS)
    assert "error: PermissionError: churches.toml is open" in capsys.readouterr().err
