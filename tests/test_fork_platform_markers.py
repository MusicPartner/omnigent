"""Guards the fork platform-marker registry against stale entries and hook regressions."""

from __future__ import annotations

import ast
import asyncio
import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from packaging.version import Version

from omnigent.onboarding.fork_harness_minimums import CLAUDE_CODE_MIN_VERSION
from tests import _fork_platform_markers as registry

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeItem:
    def __init__(self, nodeid: str) -> None:
        self.nodeid = nodeid
        self.markers: list[pytest.Mark] = []

    def add_marker(self, marker: pytest.MarkDecorator) -> None:
        self.markers.append(marker.mark)

    def get_closest_marker(self, name: str) -> pytest.Mark | None:
        return next((mark for mark in self.markers if mark.name == name), None)

    def names(self) -> list[str]:
        return [m.name for m in self.markers]


def _defined_names(path: Path) -> set[str]:
    found: set[str] = set()

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                found.add(f"{prefix}{child.name}")
                walk(child, f"{prefix}{child.name}::")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.add(f"{prefix}{child.name}")

    walk(ast.parse(path.read_text(encoding="utf-8")), "")
    return found


@pytest.mark.parametrize("entry", registry.MARKER_ENTRIES, ids=lambda e: e.target)
def test_every_entry_resolves_to_a_real_test(entry: registry.MarkerEntry) -> None:
    file_part, _, test_part = entry.target.partition("::")
    path = REPO_ROOT / file_part
    assert path.is_file(), f"registry file is gone: {file_part}"
    if test_part:
        name = test_part.split("[", 1)[0]
        assert name in _defined_names(path), f"registry test is gone: {entry.target}"


def test_every_parametrized_entry_is_a_collected_case() -> None:
    """A renamed or removed case id would leave its entry marking nothing."""
    # Browser tests are collected only where a browser runs; a stale entry there fails in CI.
    cases = [
        e.target
        for e in registry.MARKER_ENTRIES
        if "[" in e.target.partition("::")[2] and not e.target.startswith("tests/e2e_ui/")
    ]
    files = sorted({target.partition("::")[0] for target in cases})
    collected = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *files],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    ).stdout.splitlines()
    nodes = {line.strip() for line in collected}
    missing = [target for target in cases if target not in nodes]
    assert not missing, f"registry case ids that no test collects: {missing}"


def test_a_test_may_end_while_its_host_still_imports_the_pr_panel(tmp_path: Path) -> None:
    """In a fresh process, with an import of the PR panel that outlasts the test."""
    (tmp_path / "slow_pr_panel.py").write_text(
        "import sys, threading, time\n"
        "from importlib.machinery import PathFinder, SourceFileLoader\n"
        "import pytest\n"
        "ended = threading.Event()\n"
        "class Slow(SourceFileLoader):\n"
        "    def exec_module(self, module):\n"
        "        if ended.wait(20):\n"
        "            print('HALF LOADED', file=sys.__stderr__, flush=True)\n"
        "            time.sleep(1)\n"
        "        super().exec_module(module)\n"
        "class Finder:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'omnigent.runner.gh_call_tally':\n"
        "            spec = PathFinder.find_spec(name, path)\n"
        "            spec.loader = Slow(name, spec.origin)\n"
        "            return spec\n"
        "sys.meta_path.insert(0, Finder())\n"
        "@pytest.hookimpl(tryfirst=True)\n"
        "def pytest_runtest_teardown():\n"
        "    ended.set()\n",
        encoding="utf-8",
    )
    target = "tests/host/test_harness_startup_acp.py::test_values_never_appear_in_startup_frame"
    path = os.pathsep.join(filter(None, [str(tmp_path), os.environ.get("PYTHONPATH")]))
    plugin = ("-p", "slow_pr_panel")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-qs", "-p", "no:cacheprovider", *plugin, target],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": path},
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert "HALF LOADED" in result.stderr
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    "target",
    sorted(
        registry._AUTOMATION_CALL_TESTS
        | registry._CODEX_SESSION_HOME_TESTS
        | registry._CODEX_SYMLINK_TESTS
        | registry._DATABRICKS_SDK_TESTS
        | registry._FULL_HISTORY_TESTS
        | registry._OFFLINE_PREWARM_TESTS
        | registry._SLEEP_BY_THE_CLOCK_TESTS
    ),
)
def test_every_name_matched_fixture_target_resolves_to_a_real_test(target: str) -> None:
    file_part, _, test_part = target.partition("::")
    assert test_part in _defined_names(REPO_ROOT / file_part), f"test is gone: {target}"


def test_entries_are_unique_and_use_known_markers() -> None:
    targets = [(e.target, e.marker) for e in registry.MARKER_ENTRIES]
    assert len(targets) == len(set(targets))
    # "skip": an upstream test pinning behaviour the fork deliberately replaces everywhere.
    # "xfail": a non-strict Windows-only entry for an upstream timing test that is flaky there.
    known = {"posix_only", "windows_only", "skip", "xfail"}
    assert {e.marker for e in registry.MARKER_ENTRIES} <= known
    assert all("Windows" in e.reason for e in registry.MARKER_ENTRIES if e.marker == "xfail"), (
        "xfail entries are Windows timing flakes; say so in the reason"
    )


def test_hook_marks_matching_items_only() -> None:
    whole = registry.MARKER_ENTRIES[0].target
    single = next(e.target for e in registry.MARKER_ENTRIES if "::" in e.target)
    items = [
        _FakeItem(f"{whole}::test_any"),
        _FakeItem(f"{single}[param-1]"),
        _FakeItem(f"{single}_suffix"),
        _FakeItem("tests/unrelated.py::test_any"),
    ]
    registry.pytest_collection_modifyitems(items)  # type: ignore[arg-type]
    assert [i.names() for i in items] == [["posix_only"], ["posix_only"], [], []]


def test_parametrized_entry_marks_only_that_case(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = registry.MarkerEntry("tests/example.py::test_mode[slow]", "posix_only", "example")
    monkeypatch.setattr(registry, "MARKER_ENTRIES", (entry,))
    items = [
        _FakeItem("tests/example.py::test_mode[slow]"),
        _FakeItem("tests/example.py::test_mode[fast]"),
        _FakeItem("tests/example.py::test_mode"),
    ]
    registry.pytest_collection_modifyitems(items)  # type: ignore[arg-type]
    assert [i.names() for i in items] == [["posix_only"], [], []]


def test_class_entry_marks_every_method_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = registry.MarkerEntry("tests/example.py::TestExample", "posix_only", "example")
    monkeypatch.setattr(registry, "MARKER_ENTRIES", (entry,))
    items = [
        _FakeItem("tests/example.py::TestExample::test_one"),
        _FakeItem("tests/example.py::TestExample::test_two[param-1]"),
        _FakeItem("tests/example.py::TestExampleOther::test_one"),
        _FakeItem("tests/example.py::test_module_level"),
    ]
    registry.pytest_collection_modifyitems(items)  # type: ignore[arg-type]
    assert [i.names() for i in items] == [["posix_only"], ["posix_only"], [], []]


@pytest.mark.parametrize(
    ("platform", "relative", "expected"),
    [
        ("win32", registry._POSIX_ONLY_MODULES[0], True),
        ("linux", registry._POSIX_ONLY_MODULES[0], None),
        ("win32", "tests/e2e/omnigent/test_unlisted.py", None),
    ],
    ids=["listed-on-windows", "listed-elsewhere", "unlisted-on-windows"],
)
def test_ignore_collect_skips_only_listed_posix_modules_on_windows(
    monkeypatch: pytest.MonkeyPatch, platform: str, relative: str, expected: bool | None
) -> None:
    monkeypatch.setattr(registry.sys, "platform", platform)
    config = SimpleNamespace(rootpath=REPO_ROOT)

    assert registry.pytest_ignore_collect(REPO_ROOT / relative, config) is expected  # type: ignore[arg-type]


def test_every_posix_only_module_is_marked_off_windows() -> None:
    marked = {e.target for e in registry.MARKER_ENTRIES if e.marker == "posix_only"}
    assert set(registry._POSIX_ONLY_MODULES) <= marked


@pytest.mark.parametrize(("os_name", "expected"), [("nt", "thread"), ("posix", "signal")])
def test_signal_timeouts_become_thread_timeouts_on_windows(
    monkeypatch: pytest.MonkeyPatch, os_name: str, expected: str
) -> None:
    from types import SimpleNamespace

    from tests import _fork_platform_markers

    monkeypatch.setattr(_fork_platform_markers.os, "name", os_name)
    own_markers = [pytest.mark.timeout(420, method="signal").mark]
    item = SimpleNamespace(
        own_markers=own_markers, get_closest_marker=lambda _name: own_markers[0]
    )

    _fork_platform_markers._thread_timeout_on_windows(item)  # type: ignore[arg-type]

    assert own_markers[0].args == (420,)
    assert own_markers[0].kwargs == {"method": expected}


def _request_for(nodeid: str, requested: list[str] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        node=SimpleNamespace(nodeid=nodeid),
        getfixturevalue=(requested if requested is not None else []).append,
    )


def test_codex_session_home_fixture_applies_only_to_listed_tests_off_posix() -> None:
    listed = (
        "tests/inner/test_codex_executor.py"
        "::test_app_server_negotiates_direct_tools_from_server_version"
    )
    fixture = registry._codex_session_home_for_upstream_tests.__wrapped__
    requested: list[str] = []

    fixture(_request_for(f"{listed}[case-1]", requested))
    fixture(_request_for("tests/inner/test_codex_executor.py::test_unlisted", requested))

    assert requested == ([] if os.name == "posix" else ["mock_codex_session_home"])


def test_databricks_sdk_fixture_skips_listed_tests_without_the_sdk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = registry._databricks_sdk_for_upstream_tests.__wrapped__
    listed = (
        "tests/inner/test_databricks_executor.py"
        "::test_read_databrickscfg_falls_back_when_sdk_raises"
    )
    monkeypatch.setitem(sys.modules, "databricks.sdk.config", None)  # makes the import fail

    fixture(_request_for("tests/inner/test_databricks_executor.py::test_unlisted"))
    with pytest.raises(pytest.skip.Exception, match="databricks-sdk"):
        fixture(_request_for(listed))


@pytest.mark.parametrize(
    ("winerror", "expected"),
    [(1314, True), (None, "raises")],
    ids=["privilege-missing", "other-error"],
)
def test_symlink_privilege_probe_only_reports_winerror_1314(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, winerror: int | None, expected: object
) -> None:
    error = OSError("symlink refused")
    if winerror is not None:
        error.winerror = winerror  # type: ignore[attr-defined]

    def refuse(self: Path, target: object) -> None:
        raise error

    monkeypatch.setattr(Path, "symlink_to", refuse)

    if expected == "raises":
        with pytest.raises(OSError, match="symlink refused"):
            registry._symlink_privilege_is_missing(tmp_path)
    else:
        assert registry._symlink_privilege_is_missing(tmp_path) is expected


def test_stale_home_data_dirs_are_swept_and_fresh_ones_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import time

    from tests import _fork_platform_markers as markers

    monkeypatch.setattr(markers.Path, "home", classmethod(lambda cls: tmp_path))
    stale = tmp_path / "omnigent-pytest-stale"
    fresh = tmp_path / "omnigent-pytest-fresh"
    other = tmp_path / "keep-me"
    for path in (stale, fresh, other):
        path.mkdir()
    old = time.time() - 2 * 24 * 3600
    os.utime(stale, (old, old))
    os.utime(other, (old, old))

    markers._sweep_stale_home_data_dirs()

    assert not stale.exists()
    assert fresh.exists()
    assert other.exists()


def test_every_windows_collection_error_module_has_a_recorded_reason() -> None:
    entries = {e.target: e for e in registry.MARKER_ENTRIES}
    for module in registry._WINDOWS_COLLECTION_ERRORS:
        assert module in entries, f"{module} is skipped at collection without a recorded reason"
        assert entries[module].reason.strip()


@pytest.mark.parametrize("key", sorted(registry._UPSTREAM_FIXTURE_REPLACEMENTS))
def test_every_fixture_replacement_names_a_real_upstream_fixture(key: tuple[str, str]) -> None:
    path, name = key
    assert name in _defined_names(REPO_ROOT / path), f"fixture is gone: {path}::{name}"


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_fixture_setup_swaps_only_listed_upstream_fixtures_on_windows(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    original = object()
    listed = SimpleNamespace(
        baseid="tests/runtime/harnesses/test_executor_adapter.py",
        argname="short_tmp_parent",
        func=original,
    )
    other_file = SimpleNamespace(
        baseid="tests/runtime/harnesses/test_other.py", argname="short_tmp_parent", func=original
    )
    monkeypatch.setattr(registry.sys, "platform", platform)
    for fixturedef in (listed, other_file):
        hook = registry.pytest_fixture_setup(fixturedef, None)  # type: ignore[arg-type]
        next(hook)
        with pytest.raises(StopIteration):
            hook.send(None)

    expected = registry._short_tmp_parent_in_system_tempdir if platform == "win32" else original
    assert listed.func is expected
    assert other_file.func is original


def test_short_tmp_parent_replacement_is_created_and_removed() -> None:
    import tempfile

    fixture = registry._short_tmp_parent_in_system_tempdir()
    parent = next(fixture)
    assert parent.is_dir()
    assert parent.parent == Path(tempfile.gettempdir())
    with pytest.raises(StopIteration):
        next(fixture)
    assert not parent.exists()


@pytest.mark.parametrize("target", sorted(registry._TOLD_ABOUT_THE_FORK))
def test_every_test_told_about_the_fork_still_has_what_is_adapted(target: str) -> None:
    path, _, name = target.partition("::")
    assert not name or name in _defined_names(REPO_ROOT / path), f"test is gone: {target}"
    source = (REPO_ROOT / path).read_text(encoding="utf-8")
    assert registry._TOLD_ABOUT_THE_FORK[target][1] in source


@pytest.mark.parametrize("target", sorted(registry._OLD_CLAUDE_STAND_INS))
def test_every_old_claude_stand_in_is_still_there_and_old(target: str) -> None:
    name = registry._OLD_CLAUDE_STAND_INS[target]
    path = REPO_ROOT / target
    assert name in path.read_text(encoding="utf-8"), f"stand-in is gone: {target}::{name}"
    (version,) = registry._STAND_IN_VERSION.findall(path.read_text(encoding="utf-8"))
    assert Version(version) < Version(CLAUDE_CODE_MIN_VERSION), (
        f"{target} no longer needs the fixture"
    )


def test_an_old_claude_stand_in_reports_the_minimum(tmp_path: Path) -> None:
    old = 'echo "2.1.296 (Claude Code)"  # since 2.1.200\n'
    new = f'echo "{CLAUDE_CODE_MIN_VERSION} (Claude Code)"  # since 2.1.200\n'
    assert registry._reporting_the_minimum(old) == new

    write = registry._reporting_the_minimum(lambda path: path.write_text(old))
    write(tmp_path / "claude")
    assert (tmp_path / "claude").read_text() == new


@pytest.mark.parametrize("target", sorted(registry._NEWER_CLAUDE_CODE))
def test_every_newer_claude_code_expectation_names_an_upstream_test(target: str) -> None:
    path, name = target.split("::")
    source = (REPO_ROOT / path).read_text(encoding="utf-8")
    assert f"def {name}(" in source, f"test is gone: {target}"
    # The one name in the file that its adapter replaces or reads.
    adapted = {
        registry._expect_opus_without_the_marker: (
            '"opus": "system.ai.claude-opus-4-8[1m]"',
            "def native_claude_pinned_mock_session(",
        ),
        registry._ask_claude_for_a_million_tokens: ("    _seed_claude_first_run(work",),
        registry._expect_the_newer_reconnect_wording: ("Reconnect failed: Failed to reconnect ",),
        registry._queue_the_wake_up_answers_apart: (
            "def _script_turn(",
            'description="Deploy the swap",',
            # The wake-up's two answers are the script's last two.
            '"deploy", status="done", text="Pod 1/1")',
            '{"text": "The deploy finished."},\n        ],',
        ),
    }
    for text in adapted[registry._NEWER_CLAUDE_CODE[target]]:
        assert text in source, f"{path} no longer has {text}"


def test_the_wake_up_answers_wait_for_the_wake_up(monkeypatch: pytest.MonkeyPatch) -> None:
    queued: list[tuple[object, ...]] = []
    module = SimpleNamespace(
        _script_turn=lambda url, marker, responses, tool: queued.append((marker, responses, tool)),
        configure_mock_llm=lambda url, responses, *, match, required_tools: queued.append(
            (match, responses, *required_tools)
        ),
    )
    registry._queue_the_wake_up_answers_apart(SimpleNamespace(module=module), monkeypatch)

    module._script_turn("url", "plan1", [{"text": str(number)} for number in range(6)], "write")

    assert queued == [
        ("plan1", [{"text": str(number)} for number in range(4)], "write"),
        (
            'Background command "Deploy the swap" completed',
            [{"text": "4"}, {"text": "5"}],
            "write",
        ),
    ]


def test_the_newer_claude_code_expectations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pins = {"opus": "system.ai.claude-opus-4-8[1m]", "sonnet": "claude-sonnet-4-20250514[1m]"}
    started: list[str] = []
    checked: list[str] = []
    module = SimpleNamespace(
        _PINNED_CLAUDE_MODELS=pins,
        _seed_claude_first_run=lambda claude_dir, _workspace: claude_dir.mkdir(),
        expect=lambda _actual: SimpleNamespace(
            to_contain_text=lambda expected: checked.append(expected), to_be_visible="passed on"
        ),
    )
    request = SimpleNamespace(module=module, getfixturevalue=started.append)

    registry._expect_opus_without_the_marker(request, monkeypatch)
    assert started == ["native_claude_pinned_mock_session"]
    assert pins == {
        "opus": "system.ai.claude-opus-4-8",
        "sonnet": "claude-sonnet-4-20250514[1m]",
    }

    registry._ask_claude_for_a_million_tokens(request, monkeypatch)
    module._seed_claude_first_run(tmp_path / "claude", tmp_path)
    settings = json.loads((tmp_path / "claude" / "settings.json").read_text())
    assert settings == {"env": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "1000000"}}

    registry._expect_the_newer_reconnect_wording(request, monkeypatch)
    module.expect(None).to_contain_text("Reconnect failed: Failed to reconnect to broken")
    assert checked == ["Reconnect failed: Couldn't reconnect to broken"]
    assert module.expect(None).to_be_visible == "passed on"


def test_only_a_listed_module_has_its_stand_in_replaced() -> None:
    fixture = registry._old_claude_stand_ins_report_the_minimum.__wrapped__
    old = 'print("2.1.236 (Claude Code)")'
    listed = "tests/e2e_ui/start_session/test_native_picker_cli_parity.py"

    for nodeid, expected in (
        (listed, f'print("{CLAUDE_CODE_MIN_VERSION} (Claude Code)")'),
        ("tests/e2e/test_unlisted.py", old),
    ):
        module = SimpleNamespace(_CLAUDE_STUB=old)
        steps = fixture(SimpleNamespace(node=SimpleNamespace(nodeid=nodeid), module=module))
        next(steps)
        assert expected == module._CLAUDE_STUB
        next(steps, None)
        assert old == module._CLAUDE_STUB


def test_the_openapi_comparison_hides_only_what_the_fork_changes() -> None:
    upstream: dict = {}
    generated: dict = {}
    for *parents, key in registry._FORK_OPENAPI_PLACES:
        theirs, ours = upstream, generated
        for parent in parents:
            theirs, ours = theirs.setdefault(parent, {}), ours.setdefault(parent, {})
        ours[key] = "fork"
    upstream["components"]["schemas"]["HarnessStartup"] = "upstream"
    assert registry.without_fork_openapi_places(copy.deepcopy(generated), upstream) == upstream

    generated["paths"]["/v1/hosts/{host_id}/plugins"]["get"]["summary"] = "changed"
    generated["paths"]["/v1/new"] = {}
    left = registry.without_fork_openapi_places(generated, upstream)["paths"]
    assert left["/v1/hosts/{host_id}/plugins"]["get"] == {"summary": "changed"}
    assert "/v1/new" in left


@pytest.mark.parametrize(
    ("client", "method", "url", "params", "lane", "limit"),
    [
        (httpx.Client, "GET", "http://s/v1/agents", None, "tests/e2e/", "100"),
        (httpx.AsyncClient, "GET", "http://s/v1/agents?order=asc", None, "tests/e2e_ui/", "100"),
        (httpx.Client, "GET", "http://s/v1/agents", {"limit": 5}, "tests/e2e/", "5"),
        (httpx.Client, "GET", "http://s/v1/agents?limit=5", None, "tests/e2e/", "5"),
        (httpx.Client, "GET", "http://s/v1/agents", None, "tests/server/", None),
        (httpx.Client, "POST", "http://s/v1/agents", None, "tests/e2e/", None),
        (httpx.Client, "GET", "http://s/v1/sessions", None, "tests/e2e/", None),
    ],
)
def test_end_to_end_tests_read_the_whole_agent_list(
    monkeypatch: pytest.MonkeyPatch,
    client: type[httpx.Client] | type[httpx.AsyncClient],
    method: str,
    url: str,
    params: dict | None,
    lane: str,
    limit: str | None,
) -> None:
    monkeypatch.setenv("PYTEST_CURRENT_TEST", f"{lane}test_x.py::test_x (call)")
    request = client().build_request(method, url, params=params)
    assert request.url.params.get("limit") == limit


@pytest.fixture
def installed_codex(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A harmless program that the guard takes for the installed Codex."""
    program = tmp_path / ("codex.cmd" if os.name == "nt" else "codex")
    program.write_text("@exit 0\n" if os.name == "nt" else "#!/bin/sh\n", encoding="utf-8")
    program.chmod(0o755)
    # Nothing else is found, so a guard that fails starts no real program here.
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(registry, "_TEST_PROGRAM_ROOTS", ())
    return program


@pytest.mark.parametrize(
    "command",
    [
        ["codex", "--version"],
        ["{codex}", "app-server"],
        ["python", "-I", "launch.py", "{codex}"],
        ["tmux", "new-session", "-d", "'{codex}' --remote ws://127.0.0.1:1"],
        ["tmux", "new-session", "-d", "tmux wait-for go; exec codex --remote ws://127.0.0.1:1"],
        ["tmux", "new-session", "-d", "/bin/sh {script}"],
    ],
    ids=["by-name", "by-path", "launcher", "terminal", "terminal-by-name", "terminal-script"],
)
async def test_no_test_starts_the_installed_harness(
    installed_codex: Path, command: list[str]
) -> None:
    script = installed_codex.with_name("launch-x.sh")
    # An argument on Linux can hold bytes that are no text.
    start = f"exec '{installed_codex}' --remote ws://127.0.0.1:1 'caf".encode()
    script.write_bytes(start + b"\xe9'\n")
    places = {"{codex}": str(installed_codex), "{script}": str(script)}
    for place, found in places.items():
        command = [part.replace(place, found) for part in command]
    with pytest.raises(registry.RealHarnessRefused):
        subprocess.run(command, check=False)
    with pytest.raises(registry.RealHarnessRefused):
        await asyncio.create_subprocess_exec(*command)


def test_a_stand_in_a_mention_and_a_test_that_asks_are_not_refused(
    installed_codex: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert registry._installed_harness("codex --version", None) is not None
    assert registry._installed_harness(["git", "commit", "-m", "ask codex"], None) is None
    with monkeypatch.context() as asking:
        asking.setenv("PYTEST_CURRENT_TEST", "tests/e2e/test_x.py::test_x (call)")
        assert subprocess.run([str(installed_codex)], check=False).returncode == 0
    monkeypatch.setattr(registry, "_TEST_PROGRAM_ROOTS", (installed_codex.parent.resolve(),))
    assert subprocess.run([str(installed_codex)], check=False).returncode == 0


@pytest.mark.parametrize("target", registry._REAL_HARNESS_TESTS)
def test_every_test_that_may_start_a_real_harness_exists(target: str) -> None:
    file_part, _, name = target.partition("::")
    path = REPO_ROOT / file_part
    assert path.exists()
    assert not name or any(found.startswith(name) for found in _defined_names(path))


@pytest.mark.parametrize("name", sorted(registry._POSIX_HELPER_MODULES))
def test_a_posix_helper_skips_the_module_that_imports_it(name: str) -> None:
    assert REPO_ROOT.joinpath(*name.split(".")).with_suffix(".py").is_file()
    with pytest.raises(pytest.skip.Exception):
        registry._SkipPosixHelpers().find_spec(name, None)
    assert registry._SkipPosixHelpers().find_spec("tests.e2e.conftest", None) is None
