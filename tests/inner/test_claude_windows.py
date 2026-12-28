"""Windows Claude executable selection without invoking npm batch shims."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.errors import OmnigentError
from omnigent.inner import claude_windows, codex_windows
from omnigent.inner.windows_links import link_entry
from omnigent.runner.native.orchestration import _native_terminal_start_error_payload


@pytest.mark.parametrize("command", [r"C:\bin\claude.exe", "claude", "custom.cmd"])
def test_preserves_non_claude_shim(command: str) -> None:
    assert claude_windows.prefer_native_claude_exe(command) == command


@pytest.mark.parametrize("suffix", ["cmd", "CMD", "bat"])
def test_resolves_installed_binary_behind_npm_shim(tmp_path: Path, suffix: str) -> None:
    shim = tmp_path / f"claude.{suffix}"
    native = tmp_path / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
    native.parent.mkdir(parents=True)
    native.write_bytes(b"MZnative")
    assert claude_windows.prefer_native_claude_exe(str(shim)) == str(native)


def _pnpm_package(tmp_path: Path, name: str) -> Path:
    """What pnpm 11 installs: a link to the package, and the folder with its neighbours."""
    link = tmp_path / "global" / "v11" / "1-2" / "node_modules" / name
    store = tmp_path / "store" / "links" / name / "1.0.0" / "ab" / "node_modules" / name
    store.mkdir(parents=True)
    link.parent.mkdir(parents=True)
    assert link_entry(link, store)
    (tmp_path / "bin").mkdir()
    return store


def test_finds_the_native_program_of_a_pnpm_install(tmp_path: Path) -> None:
    store = _pnpm_package(tmp_path, "@anthropic-ai/claude-code")
    placeholder = store / "bin" / "claude.exe"
    placeholder.parent.mkdir()
    placeholder.write_bytes(b"echo not installed")
    native = store.with_name("claude-code-win32-x64") / "claude.exe"
    native.parent.mkdir()
    native.write_bytes(b"MZnative")
    shim = tmp_path / "bin" / "claude.CMD"
    target = r"global\v11\1-2\node_modules\@anthropic-ai\claude-code\bin\claude.exe"
    shim.write_text(f'@SETLOCAL\n@"%~dp0\\..\\{target}"   %*\n', encoding="utf-8")
    assert Path(claude_windows.prefer_native_claude_exe(str(shim))).samefile(native)
    # Where pnpm may run the package's own script, the native program is in the package.
    placeholder.write_bytes(b"MZnative")
    assert Path(claude_windows.prefer_native_claude_exe(str(shim))).samefile(placeholder)


def test_finds_the_native_codex_of_a_pnpm_install(tmp_path: Path) -> None:
    store = _pnpm_package(tmp_path, "@openai/codex")
    native = store.with_name("codex-win32-x64") / "vendor" / "x86_64" / "bin" / "codex.exe"
    native.parent.mkdir(parents=True)
    native.write_bytes(b"MZnative")
    shim = tmp_path / "bin" / "codex.CMD"
    target = r"global\v11\1-2\node_modules\@openai\codex\bin\codex.js"
    shim.write_text(
        '@SETLOCAL\n@IF EXIST "%~dp0\\node.exe" (\n'
        f'  "%~dp0\\node.exe"  "%~dp0\\..\\{target}" %*\n'
        f') ELSE (\n  node  "%~dp0\\..\\{target}" %*\n)\n',
        encoding="utf-8",
    )
    found = codex_windows.prefer_native_codex_exe(str(shim))
    assert found and Path(found).samefile(native)


@pytest.mark.parametrize("content", [None, b"#!/bin/sh\n", b""])
def test_skips_missing_or_placeholder_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes | None
) -> None:
    shim = tmp_path / "claude.cmd"
    native = tmp_path / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
    if content is not None:
        native.parent.mkdir(parents=True)
        native.write_bytes(content)
    calls = []

    def resolve(name: str) -> str:
        calls.append(name)
        return r"C:\bin\claude.exe"

    monkeypatch.setattr(claude_windows, "resolve_cli_binary", resolve)
    assert claude_windows.prefer_native_claude_exe(str(shim)) == r"C:\bin\claude.exe"
    assert calls == ["claude.exe"]


def test_preserves_shim_when_no_native_install_is_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shim = str(tmp_path / "claude.cmd")
    monkeypatch.setattr(claude_windows, "resolve_cli_binary", lambda name: None)
    assert claude_windows.prefer_native_claude_exe(shim) == shim


def test_a_terminal_never_starts_the_batch_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An argument of a batch file can run a command: ``" & calc & "``."""
    shim = tmp_path / "claude.cmd"
    shim.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setattr(claude_windows, "resolve_cli_binary", lambda name: None)
    with pytest.raises(OmnigentError) as refused:
        claude_windows.claude_terminal_program(str(shim))
    shown = _native_terminal_start_error_payload(refused.value, "Claude", session_id="conv_1")
    assert "irm https://claude.ai/install.ps1 | iex" in shown["message"][:200]
    assert str(shim) in shown["message"] and "runner log" not in shown["message"]
    installed = {"claude.exe": r"C:\bin\claude.exe"}
    monkeypatch.setattr(claude_windows, "resolve_cli_binary", installed.get)
    assert claude_windows.claude_terminal_program(str(shim)) == r"C:\bin\claude.exe"
    assert claude_windows.claude_terminal_program("no-such-program.cmd") == "no-such-program.cmd"


def test_a_terminal_never_starts_claude_by_its_bare_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The terminal opens in the workspace, which can hold a ``claude.exe`` of its own."""
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr("omnigent._platform._cli_fallback_dirs", lambda: (tmp_path / "bin",))
    with pytest.raises(OmnigentError, match="No installed Claude Code was found"):
        claude_windows.claude_terminal_program("claude")
    # The folder of Claude's own installer, which a running host does not have on its PATH yet.
    installed = tmp_path / "bin" / ("claude.exe" if os.name == "nt" else "claude")
    installed.parent.mkdir()
    installed.write_bytes(b"MZnative")
    installed.chmod(0o755)
    assert Path(claude_windows.claude_terminal_program("claude")).samefile(installed)


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_sdk_only_normalizes_windows_shims(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from omnigent.inner import claude_sdk_executor as sdk

    resolve = Mock(return_value="claude.cmd")
    prefer = Mock(return_value="claude.exe")
    monkeypatch.setattr(sdk, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(sdk, "resolve_cli_binary", resolve)
    monkeypatch.setattr(sdk, "prefer_native_claude_exe", prefer)
    assert sdk._find_system_claude() == ("claude.exe" if platform == "win32" else "claude.cmd")
    resolve.assert_called_once_with("claude", env_var="OMNIGENT_CLAUDE_PATH")
    if platform == "win32":
        prefer.assert_called_once_with("claude.cmd")
    else:
        prefer.assert_not_called()
