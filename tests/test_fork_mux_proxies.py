"""Module proxies spawn the host multiplexer for upstream modules that say ``tmux``."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from importlib import import_module
from typing import Any

import pytest

from omnigent._fork import patches
from omnigent._fork.mux_proxies import MUX_PROXIED_MODULES, MUX_SHUTIL_MODULES
from omnigent.native import mux as native_mux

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
