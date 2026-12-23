"""Fork-owned terminal tests: status relay, launch on psmux, and Windows variants."""

from __future__ import annotations

import asyncio
import shlex
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from omnigent.inner import terminal as terminal_mod
from omnigent.inner.terminal import (
    TerminalInstance,
)
from omnigent.runner.identity import RUNNER_AUTH_SECRET_ENV_VARS
from omnigent.terminals import program_status
from omnigent.terminals import psmux as psmux_mod
from omnigent.terminals.psmux import PsmuxTerminalInstance
from tests.inner import test_terminal as upstream
from tests.inner.test_terminal import _ProcessWithStdout, _SuccessfulProcess


@pytest.mark.parametrize(
    "instance_type", [TerminalInstance, PsmuxTerminalInstance], ids=["tmux", "psmux"]
)
def test_unsupported_status_relay_preserves_command_and_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, instance_type: type[TerminalInstance]
) -> None:
    monkeypatch.setattr(program_status, "program_status_relay_supported", lambda: False)
    status_path = tmp_path / "program-status.json"
    status_path.write_text("stale", encoding="utf-8")
    instance = instance_type(
        name="shell",
        session_key="main",
        socket_path=tmp_path / "mux.sock",
        private_dir=tmp_path,
        program_status_app="claude-code",
    )
    command = [sys.executable, '{"value":"space & | %PATH% Å"}', "", "trailing\\"]
    assert instance._wrap_program_status(command) is command
    assert instance.program_status is None
    assert instance.program_status_app == "claude-code"
    assert status_path.read_text(encoding="utf-8") == "stale"


@pytest.mark.parametrize(
    "instance_type", [TerminalInstance, PsmuxTerminalInstance], ids=["tmux", "psmux"]
)
@pytest.mark.parametrize("inherit_env", [False, True], ids=["isolated", "inherited"])
async def test_launch_environment_preserves_windows_override_and_exclusion_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    instance_type: type[TerminalInstance],
    inherit_env: bool,
) -> None:
    monkeypatch.setattr(terminal_mod, "IS_WINDOWS", True)
    monkeypatch.setenv("OMNIGENT_TMUX_SOCK", "parent-control-socket")
    monkeypatch.setenv("OMNIGENT_TEST_INHERITED", "ambient")
    monkeypatch.setenv("OMNIGENT_TEST_EXCLUDED", "ambient-secret")
    instance = instance_type(
        name="shell",
        session_key="main",
        socket_path=tmp_path / "mux.sock",
        private_dir=tmp_path,
        inherit_env=inherit_env,
        env={
            "OMNIGENT_TEST_KEPT": "explicit",
            "OMNIGENT_TEST_EXCLUDED": "override-secret",
            "LC_ALL": "C",
            "LANG": "operator-locale",
            **dict.fromkeys(RUNNER_AUTH_SECRET_ENV_VARS, "override-runner-secret"),
        },
        env_unset=["OMNIGENT_TEST_EXCLUDED"],
    )
    spawn = AsyncMock(return_value=_SuccessfulProcess())
    monkeypatch.setattr(
        psmux_mod if instance_type is PsmuxTerminalInstance else terminal_mod,
        "asyncio",
        SimpleNamespace(create_subprocess_exec=spawn, subprocess=asyncio.subprocess),
    )

    await instance.launch()

    environment = spawn.call_args.kwargs["env"]
    assert environment["OMNIGENT_TEST_KEPT"] == "explicit"
    assert ("OMNIGENT_TEST_INHERITED" in environment) is inherit_env
    assert "OMNIGENT_TEST_EXCLUDED" not in environment
    assert "OMNIGENT_TMUX_SOCK" not in environment
    assert not RUNNER_AUTH_SECRET_ENV_VARS.intersection(environment)
    assert environment["LC_ALL"] == "C"
    assert environment["LANG"] == "operator-locale"
    assert instance.env["OMNIGENT_TEST_EXCLUDED"] == "override-secret"


@pytest.mark.parametrize(
    "instance_type", [TerminalInstance, PsmuxTerminalInstance], ids=["tmux", "psmux"]
)
@pytest.mark.parametrize("status_app", [None, "claude-code"], ids=["plain", "status"])
async def test_launch_status_wrapper_preserves_literal_inner_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    instance_type: type[TerminalInstance],
    status_app: str | None,
) -> None:
    monkeypatch.setattr(program_status, "program_status_relay_supported", lambda: True)
    status_path = tmp_path / "program-status.json"
    status_path.write_text("stale", encoding="utf-8")
    instance = instance_type(
        name="shell",
        session_key="main",
        socket_path=tmp_path / "mux.sock",
        private_dir=tmp_path,
        command=sys.executable,
        args=['{"value":"space & | %PATH% Å"}', "", "trailing\\"],
        program_status_app=status_app,
    )
    spawn = AsyncMock(return_value=_SuccessfulProcess())
    monkeypatch.setattr(
        psmux_mod if instance_type is PsmuxTerminalInstance else terminal_mod,
        "asyncio",
        SimpleNamespace(create_subprocess_exec=spawn, subprocess=asyncio.subprocess),
    )

    await instance.launch()

    argv = spawn.call_args.args
    if instance_type is PsmuxTerminalInstance:
        command = list(argv[argv.index("--") + 1 :])
        executable = shutil.which(sys.executable) or sys.executable
    else:
        command = shlex.split(argv[-1])
        executable = sys.executable
    expected = [executable, *instance.args]
    if status_app is not None:
        expected = [
            sys.executable,
            str(Path(program_status.__file__)),
            "--state-file",
            str(status_path),
            "--app",
            status_app,
            "--",
            *expected,
        ]
        assert isinstance(instance.program_status, program_status.ProgramStatusReader)
        assert instance.program_status.path == status_path
        assert not status_path.exists()
    else:
        assert instance.program_status is None
        assert status_path.read_text(encoding="utf-8") == "stale"
    assert command == expected


@pytest.mark.parametrize(
    "instance_type", [TerminalInstance, PsmuxTerminalInstance], ids=["tmux", "psmux"]
)
async def test_launch_status_preparation_failure_does_not_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, instance_type: type[TerminalInstance]
) -> None:
    monkeypatch.setattr(program_status, "program_status_relay_supported", lambda: True)
    status_path = tmp_path / "program-status.json"
    status_path.mkdir()
    instance = instance_type(
        name="shell",
        session_key="main",
        socket_path=tmp_path / "mux.sock",
        private_dir=tmp_path,
        program_status_app="claude-code",
    )
    spawn = AsyncMock()
    monkeypatch.setattr(
        psmux_mod if instance_type is PsmuxTerminalInstance else terminal_mod,
        "asyncio",
        SimpleNamespace(
            create_subprocess_exec=spawn,
            subprocess=asyncio.subprocess,
            create_task=asyncio.create_task,
            to_thread=asyncio.to_thread,
        ),
    )

    with pytest.raises(OSError):
        await instance.launch()

    spawn.assert_not_awaited()
    assert not instance.running
    assert instance.program_status is None
    assert status_path.is_dir()


@pytest.mark.parametrize(
    "upstream_test",
    [
        upstream.test_launch_replaces_inherited_correlation_and_resets_only_for_new_launch,
        upstream.test_failed_launch_telemetry_does_not_block_or_reuse_parent_identity,
    ],
    ids=["correlation", "telemetry-failure"],
)
async def test_psmux_launch_follows_the_upstream_contract(
    upstream_test, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(upstream, "TerminalInstance", PsmuxTerminalInstance)
    monkeypatch.setattr(upstream, "terminal_mod", psmux_mod)
    await upstream_test(tmp_path, monkeypatch)


@pytest.mark.parametrize("launch_fails", [False, True])
async def test_psmux_launch_discards_previous_exit_diagnostics_before_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, launch_fails: bool
) -> None:
    instance = PsmuxTerminalInstance(
        name="codex",
        session_key="main",
        socket_path=tmp_path / "tmux.sock",
        private_dir=tmp_path,
    )
    instance._remember_exit_status("1 2")
    instance._exit_status_is_pending("1||TERM")
    instance._remember_exit_snapshot("0 10000\nprevious startup failure")

    async def spawn(*_args: object, **_kwargs: object) -> _ProcessWithStdout:
        assert instance.last_exit_status() is None
        assert instance.last_exit_signal() is None
        assert instance.last_exit_text() is None
        return _ProcessWithStdout(returncode=1 if launch_fails else 0, stderr=b"launch failed")

    monkeypatch.setattr(
        psmux_mod,
        "asyncio",
        SimpleNamespace(**{**vars(asyncio), "create_subprocess_exec": spawn}),
    )
    if launch_fails:
        with pytest.raises(RuntimeError, match="psmux launch failed"):
            await instance.launch(cwd=tmp_path)
    else:
        await instance.launch(cwd=tmp_path)

    assert instance.last_exit_status() is None
    assert instance.last_exit_signal() is None
    assert instance.last_exit_text() is None


@pytest.mark.skipif(sys.platform != "win32", reason="a .cmd shim; POSIX runs the upstream test")
def test_require_supported_tmux_treats_undecodable_version_as_unknown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A ``tmux -V`` that prints invalid UTF-8 still fails as a clear host setup error."""
    # A .cmd shim resolves through PATHEXT, standing in for the POSIX shell script.
    tmux = tmp_path / "tmux.cmd"
    tmux.write_text(
        f'@"{sys.executable}" -c "import sys; sys.stdout.buffer.write(bytes([255, 10]))"\r\n'
    )
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(
        terminal_mod.TmuxUnavailableError, match="Could not determine the installed tmux version"
    ):
        terminal_mod._require_supported_tmux()
