"""Fork wrappers for codex-native entry points, Pi auth and the model catalog store."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork import patches
from omnigent.harnesses.codex_native import bridge, main, process_registry
from omnigent.inner import pi_executor
from omnigent.models import model_catalog_store

_NAMES = (
    (main, "run_codex_native"),
    (bridge, "codex_mcp_config_overrides"),
    (process_registry, "reap_codex_native_processes_for_state_dir"),
    (pi_executor, "_fetch_shell_command_token"),
)


@pytest.mark.parametrize(("module", "name"), _NAMES)
def test_wrapper_is_installed(module: Any, name: str) -> None:
    assert hasattr(getattr(module, name), patches._ORIGINAL_ATTR)


@pytest.mark.parametrize("command", [None, "", "  "])
def test_blank_codex_command_falls_back_to_default(command: str | None) -> None:
    from omnigent.harnesses.codex_native import windows_native_patches

    seen: list[Any] = []

    def _spy(**kwargs: Any) -> None:
        seen.append(kwargs["command"])

    wrapped = windows_native_patches.wrap_run_codex_native(main, _spy)
    wrapped(server=None, session_id=None, command=command)
    wrapped(server=None, session_id=None, command="codex-x")
    assert seen == [main._DEFAULT_CODEX_COMMAND, "codex-x"]


def test_mcp_overrides_quote_windows_python_path(tmp_path: Path) -> None:
    python = "C:/Program Files/Python/python.exe"
    windows_python = python.replace("/", chr(92))
    overrides = bridge.codex_mcp_config_overrides(tmp_path, python_executable=windows_python)
    assert overrides[0] == f"mcp_servers.omnigent.command={json.dumps(windows_python)}"
    args_line = overrides[1].removeprefix("mcp_servers.omnigent.args=")
    assert ", " not in args_line
    assert json.loads(args_line)[-1] == str(tmp_path)


def test_reaper_uses_windows_cleanup_only_on_nt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnigent.harnesses.codex_native import windows_process_cleanup

    calls: list[tuple[Path, float]] = []

    def _fake(state_dir: Path, *, grace_s: float) -> int:
        calls.append((state_dir, grace_s))
        return 7

    monkeypatch.setattr(
        windows_process_cleanup, "reap_windows_codex_processes_for_state_dir", _fake
    )
    monkeypatch.setattr(process_registry.os, "name", "nt")
    assert process_registry.reap_codex_native_processes_for_state_dir(tmp_path, grace_s=2.0) == 7
    assert process_registry.reap_codex_native_processes_for_state_dir(tmp_path) == 7
    assert calls == [(tmp_path, 2.0), (tmp_path, 1.5)]


def test_write_catalog_persists_utf8_without_leftovers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "catalogs" / "codex.json"
    monkeypatch.setattr(model_catalog_store, "catalog_path", lambda *_: target)
    rows = [{"id": "m\u00e9"}]
    model_catalog_store.write_catalog("codex-native", "fp", rows)
    stored = json.loads(target.read_text(encoding="utf-8"))
    assert stored["models"] == rows
    assert [p.name for p in target.parent.iterdir()] == [target.name]


def test_pi_token_fetch_dispatches_on_platform_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.inner import windows_pi

    async def _posix(command: str, *, timeout_s: float | None = None) -> str:
        return "posix"

    seen: list[tuple[str, float]] = []

    async def _windows(command: str, *, timeout_s: float, **_: Any) -> str:
        seen.append((command, timeout_s))
        return "windows"

    monkeypatch.setattr(windows_pi, "fetch_shell_command_token_windows", _windows)
    wrapped = windows_pi.wrap_fetch_shell_command_token(pi_executor, _posix)
    monkeypatch.setattr(pi_executor, "IS_WINDOWS", False)
    assert asyncio.run(wrapped("cmd")) == "posix"
    monkeypatch.setattr(pi_executor, "IS_WINDOWS", True)
    assert asyncio.run(wrapped("cmd")) == "windows"
    assert seen == [("cmd", pi_executor._GATEWAY_AUTH_TIMEOUT_S)]
