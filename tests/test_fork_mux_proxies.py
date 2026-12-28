"""Module proxies spawn the host multiplexer for upstream modules that say ``tmux``."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import patches
from omnigent._fork.mux_proxies import _ATTACH_CHECKS, MUX_PROXIED_MODULES, MUX_SHUTIL_MODULES
from omnigent.native import mux as native_mux
from omnigent.terminals.psmux import PSMUX_OWNER_FILENAME

_PSMUX = "/opt/bin/psmux"


def _proxied_module(module_name: str) -> Any:
    module = import_module(module_name)
    patches.apply_to(module, module_name)
    return module


async def _record_exec(monkeypatch: pytest.MonkeyPatch, library: Any, argv_head: str) -> list[Any]:
    calls: list[Any] = []

    async def recorder(*args: Any, **kwargs: Any) -> None:
        calls.append(args)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", recorder)
    await library.create_subprocess_exec(argv_head, "x")
    return calls


def _record_run(monkeypatch: pytest.MonkeyPatch, library: Any, argv: list[str]) -> list[Any]:
    calls: list[Any] = []
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: calls.append(args))
    library.run(argv, check=False)
    return calls


def _spawned_program(
    monkeypatch: pytest.MonkeyPatch, module_name: str, library_name: str, argv_head: str
) -> str:
    library = getattr(_proxied_module(module_name), library_name)
    if library_name == "asyncio":
        calls = asyncio.run(_record_exec(monkeypatch, library, argv_head))
        return calls[0][0]
    return _record_run(monkeypatch, library, [argv_head, "x"])[0][0][0]


@pytest.mark.parametrize(("module_name", "library_name"), MUX_PROXIED_MODULES)
def test_proxy_spawns_the_host_multiplexer_on_windows(
    monkeypatch: pytest.MonkeyPatch, module_name: str, library_name: str
) -> None:
    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", True)
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: _PSMUX)
    program = _spawned_program(monkeypatch, module_name, library_name, "tmux")
    assert program == _PSMUX == native_mux.mux_program()


@pytest.mark.parametrize(("module_name", "library_name"), MUX_PROXIED_MODULES)
def test_proxy_keeps_tmux_off_windows(
    monkeypatch: pytest.MonkeyPatch, module_name: str, library_name: str
) -> None:
    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", False)
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: _PSMUX)
    assert _spawned_program(monkeypatch, module_name, library_name, "tmux") == "tmux"


@pytest.mark.parametrize(("module_name", "library_name"), MUX_PROXIED_MODULES)
def test_proxy_passes_other_programs_through(
    monkeypatch: pytest.MonkeyPatch, module_name: str, library_name: str
) -> None:
    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", True)
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: _PSMUX)
    assert _spawned_program(monkeypatch, module_name, library_name, "git") == "git"


def _which_lookups(monkeypatch: pytest.MonkeyPatch, module_name: str, command: str) -> list[Any]:
    lookups: list[Any] = []
    monkeypatch.setattr(shutil, "which", lambda cmd, *a, **k: lookups.append(cmd))
    _proxied_module(module_name).shutil.which(command)
    return lookups


@pytest.mark.parametrize("module_name", MUX_SHUTIL_MODULES)
def test_shutil_proxy_looks_for_the_host_multiplexer_on_windows(
    monkeypatch: pytest.MonkeyPatch, module_name: str
) -> None:
    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", True)
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: _PSMUX)
    assert _which_lookups(monkeypatch, module_name, "tmux") == [_PSMUX]
    assert _which_lookups(monkeypatch, module_name, "pi") == ["pi"]


@pytest.mark.parametrize("module_name", MUX_SHUTIL_MODULES)
def test_shutil_proxy_keeps_tmux_off_windows(
    monkeypatch: pytest.MonkeyPatch, module_name: str
) -> None:
    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", False)
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: _PSMUX)
    assert _which_lookups(monkeypatch, module_name, "tmux") == ["tmux"]


def test_subprocess_proxy_leaves_a_command_string_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", True)
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: _PSMUX)
    library = _proxied_module("omnigent.repl._tmux_pane").subprocess
    assert _record_run(monkeypatch, library, "tmux -V")[0][0] == "tmux -V"  # type: ignore[arg-type]
    assert _record_run(monkeypatch, library, [])[0][0] == []


_ATTACH = ("tmux", "-S", "C:/private/tmux.sock", "attach", "-t", "main")


@pytest.mark.parametrize("ends", ["detached", "server-gone"])
def test_a_console_attach_ends_by_detaching(monkeypatch: pytest.MonkeyPatch, ends: str) -> None:
    """A killed psmux client leaves the console raw, on its alternate screen."""
    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", True)
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: _PSMUX)
    killed: list[bool] = []
    started: list[Any] = []

    async def start(*args: Any, **options: Any) -> Any:
        started.append((args, options))
        return SimpleNamespace(kill=lambda: killed.append(True))

    commands: list[list[str]] = []

    def run(argv: list[str], **_options: Any) -> None:
        commands.append(argv)
        if ends == "server-gone":
            raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    monkeypatch.setattr(subprocess, "run", run)
    library = _proxied_module("omnigent.harnesses.claude_native.main").asyncio
    env = {"PATH": "x", "PSMUX_SESSION": "outer"}
    process = asyncio.run(library.create_subprocess_exec(*_ATTACH, env=env))
    process.kill()

    # A client that inherits the outer pane's session exits at once.
    assert started == [((_PSMUX, *_ATTACH[1:]), {"env": {"PATH": "x"}})]
    assert env["PSMUX_SESSION"] == "outer"
    assert commands == [[_PSMUX, "-S", _ATTACH[2], "detach-client", "-s", "main"]]
    assert killed == ([] if ends == "detached" else [True])


@dataclass(frozen=True)
class _Prepared:
    tmux_socket: Path | None
    tmux_target: str | None = "main"


@pytest.mark.parametrize("name", _ATTACH_CHECKS)
@pytest.mark.parametrize("windows", [True, False])
def test_a_psmux_terminal_on_this_computer_can_be_attached(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, windows: bool
) -> None:
    """psmux has no socket file; its owner record in the same folder says that it is here."""
    monkeypatch.setattr(native_mux, "_HOST_MUX_IS_WINDOWS", windows)
    monkeypatch.setattr(native_mux, "psmux_on_path", lambda: _PSMUX)
    monkeypatch.setattr(shutil, "which", lambda command, *_a, **_k: command)
    module = _proxied_module(f"omnigent.harnesses.{name}_native.main")
    check = getattr(module, _ATTACH_CHECKS[name][0])
    attachable = check(_Prepared(tmp_path / "elsewhere" / "tmux.sock"))
    assert attachable is False or "not reachable" in attachable
    (tmp_path / PSMUX_OWNER_FILENAME).write_text("1")
    attachable = check(_Prepared(tmp_path / "tmux.sock"))
    assert (attachable in (True, None)) is windows
