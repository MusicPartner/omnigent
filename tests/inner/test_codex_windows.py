"""Tests for Windows Codex CLI shim resolution."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time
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


def _login(account: str, refreshed: str, marker: str) -> str:
    return json.dumps(
        {"tokens": {"account_id": account, "refresh_token": marker}, "last_refresh": refreshed}
    )


def _homes(tmp_path: Path, private_auth: str | None) -> tuple[Path, Path]:
    """A real Codex home holding a fresh login and a private home holding ``private_auth``."""
    source, target = tmp_path / "codex", tmp_path / "private" / "codex-home"
    source.mkdir()
    target.mkdir(parents=True)
    (source / "auth.json").write_text(
        _login("account-1", "2026-12-03T18:34:55.123456789Z", "fresh login"), encoding="utf-8"
    )
    if private_auth is not None:
        (target / "auth.json").write_text(private_auth, encoding="utf-8")
    return source, target


def _without_symlink_rights(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: Path, target: object, target_is_directory: bool = False) -> None:
        raise OSError(1314, "A required privilege is not held by the client")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    monkeypatch.setattr(codex_windows, "IS_WINDOWS", True)


@pytest.mark.parametrize(
    "private_auth",
    [
        None,
        _login("account-1", "2026-11-26T13:39:00Z", "old copy"),
        # A newer copy of an account the user has since replaced must not be written back.
        _login("account-2", "2026-12-10T08:00:00Z", "previous account"),
    ],
    ids=["new-home", "stale-copy", "previous-account"],
)
def test_bridge_shares_auth_with_the_real_home_without_symlink_rights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, private_auth: str | None
) -> None:
    from omnigent.inner import codex_executor

    _without_symlink_rights(monkeypatch)
    source, target = _homes(tmp_path, private_auth)

    codex_executor._populate_codex_home_config(target, source, minimal_config=True)

    assert os.path.samefile(target / "auth.json", source / "auth.json")
    assert "fresh login" in (target / "auth.json").read_text(encoding="utf-8")
    assert codex_executor._private_codex_home_config_source(target) == source.resolve()


def test_bridge_writes_tokens_refreshed_in_a_private_home_back_to_the_real_home(
    tmp_path: Path,
) -> None:
    # Codex replaces auth.json by rename when it refreshes, which leaves the private home
    # with its own newer login; the next launch must not lose that rotated refresh token.
    refreshed = _login("account-1", "2026-12-10T08:00:00Z", "refreshed by codex")
    source, target = _homes(tmp_path, refreshed)

    codex_windows.sync_private_credentials(target, source)

    assert (source / "auth.json").read_text(encoding="utf-8") == refreshed
    assert os.path.samefile(target / "auth.json", source / "auth.json")
    assert sorted(path.name for path in source.iterdir()) == ["auth.json"]


def test_bridge_compares_offset_less_and_aware_refresh_times(tmp_path: Path) -> None:
    refreshed = _login("account-1", "2026-12-10T08:00:00", "naive newer")
    source, target = _homes(tmp_path, refreshed)

    codex_windows.sync_private_credentials(target, source)

    assert (source / "auth.json").read_text(encoding="utf-8") == refreshed


def test_bridge_leaves_a_private_override_untouched(tmp_path: Path) -> None:
    private_auth = '{"override": true}'
    source, target = _homes(tmp_path, private_auth)
    real_login = (source / "auth.json").read_text(encoding="utf-8")

    codex_windows.sync_private_credentials(target, source)

    assert (target / "auth.json").read_text(encoding="utf-8") == private_auth
    assert (source / "auth.json").read_text(encoding="utf-8") == real_login


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL APIs")
def test_staged_codex_home_grants_only_owner_system_and_administrators(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Upstream stages the home with ``mkdir``/``mkdtemp``; on Windows that sets a private DACL."""
    import subprocess
    import tempfile

    from omnigent.inner.codex_staging import CODEX_HOME_PREFIX, codex_home_staging_root

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    root = codex_home_staging_root()
    home = Path(tempfile.mkdtemp(prefix=CODEX_HOME_PREFIX, dir=root))

    listing = subprocess.run(["icacls", str(home)], capture_output=True, text=True, check=True)
    entries = [
        line.split(str(home))[-1].strip() for line in listing.stdout.splitlines() if ":(" in line
    ]
    principals = {entry.rsplit(":(", 1)[0].upper() for entry in entries}
    allowed = {"NT AUTHORITY\\SYSTEM", "BUILTIN\\ADMINISTRATORS", "OWNER RIGHTS"}
    assert len(principals) == len(entries) and principals <= allowed, entries


def test_find_codex_cli_uses_native_binary_behind_windows_npm_shim(
    monkeypatch, tmp_path: Path
) -> None:
    """Windows must bypass cmd.exe so structured ``-c`` values stay one argv item."""
    from omnigent.inner import codex_executor as ce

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

    monkeypatch.setattr(ce, "IS_WINDOWS", True)
    monkeypatch.setattr(
        ce,
        "resolve_cli_binary",
        lambda name, **_kwargs: str(shim) if name == "codex" else None,
    )

    assert ce._find_codex_cli() == str(native)


@pytest.mark.parametrize(("windows", "runs", "said"), [(True, 1, 1), (False, 3, 3)])
def test_a_timed_out_plugin_list_is_not_run_again(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    windows: bool,
    runs: int,
    said: int,
) -> None:
    from omnigent.spec import codex_plugin_skills

    (tmp_path / "plugins" / "cache").mkdir(parents=True)
    commands: list[list[str]] = []
    loaded: list[int] = []

    def run(argv: list[str], **kwargs: object) -> None:
        commands.append(argv)
        raise subprocess.TimeoutExpired(argv, 5)

    monkeypatch.setattr(codex_windows, "IS_WINDOWS", windows)
    monkeypatch.setattr(codex_plugin_skills.subprocess, "run", run)
    monkeypatch.setattr("omnigent.inner.codex_executor._find_codex_cli", lambda: "codex")
    monkeypatch.setattr(
        codex_plugin_skills, "_loaded_plugin_skills", lambda *_: loaded.append(1) or []
    )

    with caplog.at_level(logging.INFO, logger=codex_plugin_skills.__name__):
        for _ in range(3):
            codex_plugin_skills.discover_codex_plugin_skills(tmp_path, "all")

    assert (len(commands), len(loaded)) == (runs, 3)
    assert caplog.text.count("Codex plugin inventory unavailable") == said

    later = time.monotonic() + codex_windows.PLUGIN_LIST_RETRY_S + 1
    monkeypatch.setattr(codex_windows.time, "monotonic", lambda: later)
    codex_plugin_skills.discover_codex_plugin_skills(tmp_path, "all")

    assert len(commands) == runs + 1
