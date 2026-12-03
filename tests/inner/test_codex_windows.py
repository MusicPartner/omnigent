"""Tests for Windows Codex CLI shim resolution."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.inner import codex_windows


def test_prefer_native_codex_exe_leaves_non_shim_path_unchanged() -> None:
    assert codex_windows.prefer_native_codex_exe(r"C:\bin\codex.exe") == r"C:\bin\codex.exe"


def test_prefer_native_codex_exe_finds_vendor_exe_behind_cmd_shim(tmp_path: Path) -> None:
    shim = tmp_path / "npm" / "codex.cmd"
    native = (
        shim.parent
        / "node_modules"
        / "@openai"
        / "codex"
        / "node_modules"
        / "@openai"
        / "codex-win32-x64"
        / "vendor"
        / "x86_64-pc-windows-msvc"
        / "bin"
        / "codex.exe"
    )
    shim.parent.mkdir(parents=True)
    shim.write_text("@echo off\n", encoding="utf-8")
    native.parent.mkdir(parents=True)
    native.write_bytes(b"native")

    assert codex_windows.prefer_native_codex_exe(str(shim)) == str(native)


def test_prefer_native_codex_exe_handles_uppercase_cmd_suffix(tmp_path: Path) -> None:
    shim = tmp_path / "npm" / "codex.CMD"
    native = shim.parent / "node_modules" / "@openai" / "codex" / "vendor" / "win" / "codex.exe"
    shim.parent.mkdir(parents=True)
    shim.write_text("@echo off\n", encoding="utf-8")
    native.parent.mkdir(parents=True)
    native.write_bytes(b"native")

    assert codex_windows.prefer_native_codex_exe(str(shim)) == str(native)


def test_prefer_native_codex_exe_falls_back_to_resolver_without_vendor_exe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    shim = tmp_path / "npm" / "codex.cmd"
    shim.parent.mkdir(parents=True)
    shim.write_text("@echo off\n", encoding="utf-8")

    monkeypatch.setattr(codex_windows, "resolve_cli_binary", lambda name: r"C:\bin\codex.exe")
    assert codex_windows.prefer_native_codex_exe(str(shim)) == r"C:\bin\codex.exe"


def test_prefer_native_codex_exe_returns_shim_when_resolver_finds_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    shim = tmp_path / "npm" / "codex.cmd"
    shim.parent.mkdir(parents=True)
    shim.write_text("@echo off\n", encoding="utf-8")

    monkeypatch.setattr(codex_windows, "resolve_cli_binary", lambda name: None)
    assert codex_windows.prefer_native_codex_exe(str(shim)) == str(shim)


def test_find_codex_cli_on_non_windows_returns_resolver_value_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``.cmd`` path is never shim-resolved off Windows."""
    from omnigent.inner import codex_executor as ce

    monkeypatch.setattr(ce, "IS_WINDOWS", False)
    monkeypatch.setattr(ce, "resolve_cli_binary", lambda name, **_kwargs: r"C:\npm\codex.cmd")
    assert ce._find_codex_cli() == r"C:\npm\codex.cmd"


@pytest.mark.parametrize("mode", ["elevated", "unelevated"])
def test_native_codex_windows_sandbox_explicit_modes(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(codex_windows, "IS_WINDOWS", True)
    assert (
        codex_windows.native_codex_windows_sandbox(
            {codex_windows.CODEX_WINDOWS_SANDBOX_ENV_VAR: mode}
        )
        == mode
    )


def test_native_codex_windows_sandbox_unset_preserves_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(codex_windows, "IS_WINDOWS", True)
    assert codex_windows.native_codex_windows_sandbox({}) is None


@pytest.mark.parametrize("value", ["", "auto", "UNELEVATED", "unelevated "])
def test_native_codex_windows_sandbox_rejects_invalid_values(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setattr(codex_windows, "IS_WINDOWS", True)
    with pytest.raises(ValueError, match="OMNIGENT_CODEX_WINDOWS_SANDBOX"):
        codex_windows.native_codex_windows_sandbox(
            {codex_windows.CODEX_WINDOWS_SANDBOX_ENV_VAR: value}
        )


def test_native_codex_windows_sandbox_ignored_off_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(codex_windows, "IS_WINDOWS", False)
    assert (
        codex_windows.native_codex_windows_sandbox(
            {codex_windows.CODEX_WINDOWS_SANDBOX_ENV_VAR: "invalid"}
        )
        is None
    )


def _homes(tmp_path: Path, *, copy_is_newer: bool) -> tuple[Path, Path]:
    source, target = tmp_path / "codex", tmp_path / "private" / "codex-home"
    source.mkdir()
    target.mkdir(parents=True)
    (source / "auth.json").write_text('{"tokens": "fresh login"}', encoding="utf-8")
    (target / "auth.json").write_text('{"tokens": "old copy"}', encoding="utf-8")
    older, newer = 1_700_000_000, 1_800_000_000
    os.utime(source / "auth.json", (newer, older if copy_is_newer else newer))
    os.utime(target / "auth.json", (newer, newer if copy_is_newer else older))
    return source, target


def test_bridge_replaces_credential_copy_older_than_the_real_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.inner import codex_executor

    monkeypatch.setattr(codex_windows, "IS_WINDOWS", True)
    source, target = _homes(tmp_path, copy_is_newer=False)

    codex_executor._populate_codex_home_config(target, source, minimal_config=True)

    assert (target / "auth.json").read_text(encoding="utf-8") == '{"tokens": "fresh login"}'


def test_bridge_keeps_credential_copy_refreshed_after_the_real_home(tmp_path: Path) -> None:
    source, target = _homes(tmp_path, copy_is_newer=True)

    codex_windows.drop_stale_credential_copies(target, source)

    assert (target / "auth.json").read_text(encoding="utf-8") == '{"tokens": "old copy"}'
