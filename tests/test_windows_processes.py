"""Windows process and shell fixes: native shells, auth commands, state lock, Pi quoting."""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from omnigent import _platform, windows_path_fixes
from omnigent import windows_interactive_shells as windows_shells
from omnigent.harnesses.codex_native import windows_bridge_lock
from omnigent.harnesses.pi_native import auth_command as pi_auth_command
from omnigent.harnesses.pi_native import credentials as pi_credentials
from omnigent.harnesses.pi_native import windows_auth_command
from omnigent.inner import codex_executor, pi_windows_auth, windows_codex_auth
from omnigent.inner.qwen_executor import QwenExecutor
from omnigent.models import model_catalog
from omnigent.windows_exec import NO_CWD_SEARCH

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="runs Windows shells")

SYSTEM32_BASH = r"C:\Windows\System32\bash.exe"
GIT_BASH = r"C:\Program Files\Git\bin\bash.exe"


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", True)


def _fake_machine(monkeypatch: pytest.MonkeyPatch, installed: dict[str, str]) -> None:
    """Make ``shutil.which`` and ``isfile`` see only *installed* (name -> path)."""
    monkeypatch.setattr(windows_shells.shutil, "which", installed.get)
    paths = set(installed.values()) | {GIT_BASH} if "git" in installed else set(installed.values())
    monkeypatch.setattr(windows_shells.os.path, "isfile", lambda path: path in paths)
    monkeypatch.setattr(windows_shells.Path, "resolve", lambda self: self)


def test_windows_shells_prefer_native_and_skip_wsl_bash(
    windows: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_machine(
        monkeypatch,
        {"powershell": r"C:\ps\powershell.exe", "cmd": r"C:\w\cmd.exe", "bash": SYSTEM32_BASH},
    )
    assert windows_shells.installed_windows_shells() == ["powershell", "cmd"]
    assert windows_shells.resolve_windows_shell("bash") is None
    default = windows_shells.wrap_default_interactive_shell(lambda: "bash")
    assert default() == "powershell"


@pytest.mark.windows_only
def test_windows_shells_offer_git_bash_last(
    windows: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_machine(
        monkeypatch,
        {
            "pwsh": r"C:\pwsh.exe",
            "powershell": r"C:\ps.exe",
            "cmd": r"C:\cmd.exe",
            "git": r"C:\Program Files\Git\cmd\git.exe",
            "bash": SYSTEM32_BASH,
        },
    )
    shells = windows_shells.wrap_installed_interactive_shells(lambda: ["bash"])()
    assert shells == ["pwsh", "powershell", "cmd", "bash"]
    assert windows_shells.resolve_windows_shell("bash") == GIT_BASH


def test_windows_shell_names_are_normalized_and_resolved(
    windows: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    normalize = windows_shells.wrap_normalize_interactive_shells(lambda shells: ["upstream"])
    assert normalize(["cmd", "zsh", "pwsh", "cmd"]) == ["cmd", "pwsh"]
    _fake_machine(monkeypatch, {"cmd": r"C:\w\cmd.exe"})
    resolve = windows_shells.wrap_resolve_interactive_shell(lambda name: "upstream")
    assert resolve("cmd") == r"C:\w\cmd.exe"
    assert resolve("zsh") is None


def test_shell_wrappers_delegate_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", False)
    assert windows_shells.wrap_installed_interactive_shells(lambda: ["zsh"])() == ["zsh"]
    assert windows_shells.wrap_default_interactive_shell(lambda: "zsh")() == "zsh"


@windows_only
def test_patched_platform_offers_a_native_shell() -> None:
    shells = _platform.installed_interactive_shells()
    assert shells[0] == _platform.default_interactive_shell()
    assert shells[0] in {"pwsh", "powershell", "cmd"}
    assert _platform.normalize_interactive_shells(shells) == shells
    resolved = _platform._resolve_interactive_shell(shells[0])
    assert resolved is not None
    assert "system32\\bash" not in resolved.lower()


def _run_in_cmd(command_line: str) -> str:
    """Run *command_line* the way ``cmd /s /c "<line>"`` does and return stdout."""
    result = subprocess.run(
        f'cmd.exe /d /s /c "{command_line}"', capture_output=True, text=True, check=True
    )
    return result.stdout


@windows_only
@pytest.mark.parametrize("key", ["sk-test-123", "key with 'quote' & $x %PATH%", 'a\\b"c'])
def test_static_key_auth_command_prints_the_key_exactly(key: str) -> None:
    argv = windows_codex_auth.auth_command_argv(f"printf %s {shlex.quote(key)}")
    # Codex starts the argv directly; cmd would expand %VAR% and mishandle \", so only plain keys.
    assert subprocess.run(argv, capture_output=True, text=True, check=True).stdout == key
    if key.isalnum() or key.startswith("sk-"):
        assert _run_in_cmd(subprocess.list2cmdline(argv)) == key


@windows_only
def test_env_reference_auth_command_reads_the_child_environment() -> None:
    argv = windows_codex_auth.auth_command_argv('printf %s "$OMNIGENT_CODEX_GATEWAY_TOKEN"')
    env = {**os.environ, "OMNIGENT_CODEX_GATEWAY_TOKEN": "env-token"}
    result = subprocess.run(argv, capture_output=True, text=True, check=True, env=env)
    assert result.stdout == "env-token"
    literal = windows_codex_auth.auth_command_argv("printf %s '$HOME'")
    assert subprocess.run(literal, capture_output=True, text=True, check=True).stdout == "$HOME"


def _mint_in_runner(command: str) -> str:
    return asyncio.run(pi_windows_auth.run_auth_command_windows(command, timeout_s=30))[1]


def _mint_as_codex(command: str) -> str:
    argv = windows_codex_auth.auth_command_argv(command)
    return subprocess.run(argv, capture_output=True, text=True, check=True).stdout


def _mint_for_bedrock(command: str) -> str:
    argv = windows_path_fixes._windows_shell_argv(["/bin/sh", "-c", command])
    return subprocess.run(argv, capture_output=True, text=True, check=True).stdout


def _mint_for_model_listing(command: str) -> str:
    provider = model_catalog.ResolvedModelProvider(kind="gateway", auth_command=command)
    return model_catalog._resolve_bearer_token(provider)


def _mint_for_pi_catalog(command: str) -> str:
    return pi_credentials._run_auth_command(command) or ""


def _mint_for_qwen(command: str) -> str:
    executor = QwenExecutor(
        qwen_path="qwen",
        gateway_base_url="https://api.example.test/v1",
        gateway_auth_command=command,
    )
    return asyncio.run(executor._resolve_gateway_env())["OPENAI_API_KEY"]


@windows_only
@pytest.mark.parametrize(
    "mint",
    [
        _mint_in_runner,
        _mint_as_codex,
        _mint_for_bedrock,
        _mint_for_model_listing,
        _mint_for_pi_catalog,
        _mint_for_qwen,
    ],
)
def test_an_auth_command_ignores_a_program_in_the_workspace(
    mint: Callable[[str], str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed, workspace = tmp_path / "installed", tmp_path / "workspace"
    for folder in (installed, workspace):
        folder.mkdir()
        (folder / "get-token.cmd").write_text(f"@echo {folder.name}-%1\n", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{installed}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv(NO_CWD_SEARCH, raising=False)
    monkeypatch.chdir(workspace)
    assert mint("get-token a").strip() == "installed-a"
    # An explicit relative path still names the workspace.
    assert mint(r".\get-token b").strip() == "workspace-b"


@windows_only
@pytest.mark.parametrize("command", ['"{}" a', '"{}" "a"', '"{}" a | findstr "minted"'])
def test_model_listing_auth_command_may_quote_its_program_path(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = tmp_path / "Program Files" / "get token.cmd"
    tool.parent.mkdir()
    tool.write_text("@echo minted-%~1\n", encoding="utf-8")
    monkeypatch.delenv(NO_CWD_SEARCH, raising=False)
    assert _mint_for_model_listing(command.format(tool)).strip() == "minted-a"


def test_the_default_shell_argv_is_upstreams_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", False)
    argv = _platform.default_shell_argv("mint-token")
    assert argv[-2:] == ["-c", "mint-token"]


@windows_only
def test_static_key_auth_command_runs_in_powershell() -> None:
    argv = windows_codex_auth.auth_command_argv("printf %s dummy-key")
    quoted = " ".join("'" + part.replace("'", "''") + "'" for part in argv)
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"& {quoted}"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout == "dummy-key"


@windows_only
def test_provider_overrides_use_the_windows_auth_command() -> None:
    overrides = codex_executor._provider_codex_config_overrides(
        model="m",
        base_url="https://api.example.test/v1",
        auth_command="printf %s dummy-key",
        wire_api="responses",
    )
    provider = next(item for item in overrides if item.startswith("model_providers."))
    assert 'command="sh"' not in provider
    assert json.dumps(sys.executable) in provider
    assert "dummy-key" in provider


def test_provider_overrides_wrapper_keeps_posix_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", False)
    wrapped = windows_codex_auth.wrap_provider_codex_config_overrides(lambda **_: ["x"])
    assert wrapped(auth_command="printf %s k") == ["x"]


def test_bridge_state_lock_serializes_on_windows(windows: None, tmp_path: Path) -> None:
    lock = windows_bridge_lock.wrap_bridge_state_lock(lambda *_: None, "state.lock")
    entered = threading.Event()
    release = threading.Event()
    acquired_second = threading.Event()

    def hold() -> None:
        with lock(tmp_path):
            entered.set()
            release.wait(5)

    def contend() -> None:
        with lock(tmp_path):
            acquired_second.set()

    holder = threading.Thread(target=hold)
    holder.start()
    assert entered.wait(5)
    contender = threading.Thread(target=contend)
    contender.start()
    assert not acquired_second.wait(0.5)
    release.set()
    holder.join(5)
    contender.join(5)
    assert acquired_second.is_set()


@windows_only
def test_pi_auth_command_line_runs_under_cmd(tmp_path: Path) -> None:
    helper = tmp_path / "dir with space" / "print_args.py"
    helper.parent.mkdir()
    helper.write_text("import sys; sys.stdout.write('|'.join(sys.argv[1:]))", encoding="utf-8")
    config = tmp_path / "auth config.json"

    def upstream() -> str:
        return "!" + shlex.join([sys.executable, str(helper), str(config)])

    line = windows_auth_command.wrap_auth_command(upstream)()
    assert "'" not in line
    assert _run_in_cmd(line[1:]) == str(config)


def test_pi_patch_is_registered() -> None:
    assert hasattr(pi_auth_command.wrap_auth_command, "__fork_original__")


def test_unhashable_shell_entries_are_ignored(windows: None) -> None:
    normalize = windows_shells.wrap_normalize_interactive_shells(lambda shells: ["upstream"])
    assert normalize([["cmd"], {"cmd": 1}, "cmd"]) == ["cmd"]


@pytest.mark.parametrize("server_on_windows", [True, False])
def test_the_server_keeps_every_shell_a_host_reports(
    monkeypatch: pytest.MonkeyPatch, server_on_windows: bool
) -> None:
    """A host's inventory is the host's: the server's platform must not filter it."""
    from omnigent.server.host_registry import HostRegistry
    from omnigent.server.routes._sessions.common import host_interactive_shells_for_request
    from tests.server.test_host_registry import FakeWebSocket, _make_hello

    monkeypatch.setattr(_platform, "IS_WINDOWS", server_on_windows)
    registry = HostRegistry()
    for host_id, reported, kept in (
        ("host_posix", ["zsh", "invalid", "zsh", "fish", "bash"], ["zsh", "fish", "bash"]),
        (
            "host_windows",
            ["pwsh", "cmd.exe", "powershell", "cmd", "bash"],
            ["pwsh", "powershell", "cmd", "bash"],
        ),
    ):
        hello = _make_hello()
        hello.interactive_shells = reported
        registry.register(host_id, FakeWebSocket(), hello, owner="alice")  # type: ignore[arg-type]
        assert registry.interactive_shells(host_id) == kept
        assert (
            host_interactive_shells_for_request(
                host_id, host_registry=registry, runner_router=None
            )
            == kept
        )
