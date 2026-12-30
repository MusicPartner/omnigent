"""Hardening of the psmux backend: launch timeout, cleanup and PATH-only resolution."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent.inner.datamodel import TerminalEnvSpec
from omnigent.native import mux as native_mux
from omnigent.terminals import psmux as psmux_module
from omnigent.terminals.psmux import PsmuxTerminalInstance, PsmuxTerminalMuxBackend


def _instance(tmp_path: Path) -> PsmuxTerminalInstance:
    return PsmuxTerminalInstance(
        name="t",
        session_key="s",
        socket_path=tmp_path / "sock",
        private_dir=tmp_path,
        command="cmd.exe",
    )


@pytest.fixture(autouse=True)
def _fixed_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(psmux_module, "psmux_executable", lambda: "psmux")


async def test_launch_timeout_kills_process_and_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(psmux_module, "_PSMUX_LAUNCH_TIMEOUT_S", 0.05)
    instance = _instance(tmp_path)
    killed = AsyncMock()
    monkeypatch.setattr(instance, "_tmux", killed)

    async def hang() -> tuple[bytes, bytes]:
        await asyncio.sleep(30)
        return b"", b""

    process = SimpleNamespace(
        returncode=None, communicate=hang, kill=lambda: None, wait=AsyncMock(return_value=0)
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    with pytest.raises(RuntimeError, match="timed out"):
        await instance.launch(cwd=tmp_path)
    process.wait.assert_awaited()
    killed.assert_awaited_with("kill-server")
    assert not instance.running


async def test_launch_failure_decodes_non_utf8_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    instance = _instance(tmp_path)
    process = SimpleNamespace(returncode=1, communicate=AsyncMock(return_value=(b"", b"bad \xff")))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    with pytest.raises(RuntimeError, match="rc=1"):
        await instance.launch(cwd=tmp_path)


@pytest.mark.parametrize("fails", [False, True])
async def test_a_started_server_forgets_only_a_sign_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fails: bool,
) -> None:
    monkeypatch.delenv("COPILOT_GITHUB_TOKEN", raising=False)
    instance = _instance(tmp_path)
    instance.env = {
        "COPILOT_PROVIDER_API_KEY": "example-key",
        # On a passthrough connection the person's key is one of the headers.
        "COPILOT_PROVIDER_HEADERS": "X-Example-Key: example-key",
        "EXAMPLE_NAME": "kept",
    }
    tmux = AsyncMock(side_effect=RuntimeError("no server") if fails else None)
    monkeypatch.setattr(instance, "_tmux", tmux)
    process = SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))

    await instance.launch(cwd=tmp_path)

    # The program runs with its sign-in, so a server that keeps it does not end the session.
    assert instance.running
    assert ("psmux still shows COPILOT_PROVIDER_API_KEY" in caplog.text) is fails
    assert "example-key" not in caplog.text
    assert [call.args for call in tmux.await_args_list] == [
        ("set-environment", "-g", "-u", name)
        for name in ("COPILOT_PROVIDER_API_KEY", "COPILOT_PROVIDER_HEADERS")
    ]


@pytest.mark.parametrize("own_value", ["", "1"])
async def test_a_session_starts_without_spare_shells_and_its_pane_keeps_the_persons_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, own_value: str
) -> None:
    monkeypatch.setenv("PSMUX_NO_WARM", own_value)
    process = SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))
    spawn = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    await _instance(tmp_path).launch(cwd=tmp_path)

    command = spawn.await_args.args
    assert spawn.await_args.kwargs["env"]["PSMUX_NO_WARM"] == "1"
    options = command[: command.index("--")]
    assert options[options.index("-e") + 1] == f"PSMUX_NO_WARM={own_value}"


def test_create_removes_private_dir_when_setup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[Path] = []
    real_mkdtemp = psmux_module.tempfile.mkdtemp

    def mkdtemp(**kwargs: Any) -> str:
        path = real_mkdtemp(dir=tmp_path, **kwargs)
        created.append(Path(path))
        return path

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("claim failed")

    monkeypatch.setattr(PsmuxTerminalMuxBackend, "validate_available", lambda self: None)
    monkeypatch.setattr(psmux_module.tempfile, "mkdtemp", mkdtemp)
    monkeypatch.setattr(psmux_module.owner_claim, "write_owner_claim", boom)
    with pytest.raises(OSError, match="claim failed"):
        PsmuxTerminalMuxBackend().create("t", "s", TerminalEnvSpec(command="cmd.exe"))
    assert len(created) == 1
    assert not created[0].exists()


def test_executable_resolves_from_absolute_path_entries_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    psmux_module._psmux_on_path_cached.cache_clear()
    try:
        monkeypatch.setattr(native_mux, "IS_WINDOWS", False)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        tool = bin_dir / "psmux"
        tool.write_text("x")
        monkeypatch.chdir(tmp_path)
        (tmp_path / "psmux").write_text("planted")
        monkeypatch.setenv("PATH", f".{psmux_module.os.pathsep}{bin_dir}")
        assert psmux_module.psmux_executable() == str(tool)
        monkeypatch.setattr(native_mux.os, "pathsep", ";")
        psmux_module._psmux_on_path_cached.cache_clear()
        monkeypatch.setenv("PATH", ".")
        # Only the planted copy exists: never return it; the bare name fails as before.
        assert psmux_module.psmux_executable() == "psmux"
    finally:
        psmux_module._psmux_on_path_cached.cache_clear()


def test_reap_does_not_count_a_dir_that_survives_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.inner import terminal as terminal_module

    entry = tmp_path / f"{terminal_module._TERMINAL_DIR_PREFIX}x"
    entry.mkdir()
    monkeypatch.setattr(psmux_module, "warn_if_psmux_outdated", lambda: None)
    monkeypatch.setattr(terminal_module, "_terminals_tmp_root", lambda: tmp_path)
    monkeypatch.setattr(psmux_module.owner_claim, "read_owner_claim", lambda *_a, **_k: object())
    monkeypatch.setattr(psmux_module.owner_claim, "owner_is_gone", lambda *_a, **_k: True)
    monkeypatch.setattr(
        psmux_module.subprocess, "run", lambda *_a, **_k: SimpleNamespace(returncode=0, stderr=b"")
    )
    monkeypatch.setattr(psmux_module.shutil, "rmtree", lambda *_a, **_k: None)
    assert psmux_module.reap_orphaned_psmux_terminals() == 0


def test_warm_spare_spawner_pid_is_read_from_its_command_line() -> None:
    from omnigent.terminals.psmux import _warm_spawner_pid

    spare = ["psmux.exe", "server", "-s", "__warm__", "-L", "sock-1", "--spawner", "4242:1234"]
    assert _warm_spawner_pid(spare) == 4242
    assert _warm_spawner_pid(["psmux.exe", "server", "-s", "omnigent-claude-main-1"]) is None
    assert _warm_spawner_pid(["psmux.exe", "server", "-s", "__warm__", "--spawner"]) is None


def test_only_own_spares_with_an_exited_spawner_are_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psutil

    from omnigent.terminals import psmux

    killed: list[int] = []

    class _Process:
        def __init__(self, pid: int, cmdline: list[str], socket: str | None = None) -> None:
            self.pid = pid
            self.info = {"name": "psmux.exe", "cmdline": cmdline}
            self._socket = socket

        def environ(self) -> dict[str, str]:
            return {"PSMUX_SOCKET_PATH": self._socket} if self._socket else {}

        def kill(self) -> None:
            killed.append(self.pid)

    def spare(spawner: int, *namespace: str) -> list[str]:
        return ["psmux.exe", "server", "-s", "__warm__", *namespace, "--spawner", f"{spawner}:9"]

    own_socket = r"C:\Temp\omnigent-terminal-ab12\psmux.sock"
    processes = [
        _Process(1, spare(100, "-L", "sock-1aa6cbfb9938fb31"), own_socket),
        _Process(2, spare(200, "-L", "sock-1aa6cbfb9938fb31"), own_socket),
        _Process(3, ["psmux.exe", "server", "-s", "omnigent-claude-main-1"], own_socket),
        # The user's own servers: a new session takes over the spare and keeps its command line.
        _Process(4, spare(100)),
        _Process(5, spare(100, "-L", "sock-9f00cbfb9938fb31"), r"C:\work\psmux.sock"),
    ]
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: processes)
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: pid == 200)

    assert psmux.reap_orphaned_warm_servers() == 1
    assert killed == [1]
