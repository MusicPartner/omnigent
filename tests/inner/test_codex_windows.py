"""Tests for Windows Codex CLI shim resolution."""

from __future__ import annotations

import json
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


@pytest.mark.parametrize("vendored", [True, False], ids=["vendor-exe", "own-wrapper"])
def test_a_configured_codex_shim_runs_only_the_exe_installed_beside_it(
    vendored: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.inner import codex_harness

    shim = tmp_path / "codex.cmd"
    shim.write_text("@echo off\n", encoding="utf-8")
    # Linux passes over a configured path that is not a program.
    shim.chmod(0o755)
    native = tmp_path / "node_modules/@openai/codex/vendor/x/codex.exe"
    if vendored:
        native.parent.mkdir(parents=True)
        native.write_bytes(b"")
    monkeypatch.setattr(codex_windows, "resolve_cli_binary", lambda name: r"C:\other\codex.exe")
    monkeypatch.setenv("OMNIGENT_CODEX_PATH", str(shim))

    if vendored or os.name != "nt":
        expected = native if os.name == "nt" else shim
        assert codex_harness.resolve_harness_path("codex") == str(expected)
    else:
        # Windows could run parts of the arguments as commands, also through one's own wrapper.
        with pytest.raises(ImportError, match=r"OMNIGENT_CODEX_PATH to a codex\.exe"):
            codex_harness.resolve_harness_path("codex")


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


def test_a_batch_file_without_its_native_program_is_not_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """An argument of a batch file can run a command: ``" & calc & "``."""
    shim = tmp_path / "npm" / "codex.cmd"
    shim.parent.mkdir(parents=True)
    shim.write_text("@echo off\n", encoding="utf-8")

    monkeypatch.setattr(codex_windows, "resolve_cli_binary", lambda name: None)
    assert codex_windows.prefer_native_codex_exe(str(shim)) is None
    assert "npm install -g @openai/codex" in caplog.text


@pytest.fixture
def lone_shims(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A folder where Codex and Claude are only batch files."""
    from omnigent.harnesses.codex_native import app_server
    from omnigent.inner import claude_windows, codex_executor
    from omnigent.onboarding import harness_install

    for name in ("codex", "claude"):
        (tmp_path / f"{name}.cmd").write_text("@echo off\n", encoding="utf-8")

    def resolve(name: str, **_options: object) -> str | None:
        shim = tmp_path / f"{name}.cmd"
        return str(shim) if shim.exists() else None

    assert app_server._find_codex_cli is codex_executor._find_codex_cli
    monkeypatch.setattr(codex_windows, "IS_WINDOWS", True)
    for module in (codex_windows, claude_windows, codex_executor, harness_install):
        monkeypatch.setattr(module, "resolve_cli_binary", resolve)
    monkeypatch.setattr("omnigent._platform.resolve_cli_binary", resolve)
    return tmp_path


def test_the_chat_says_why_a_lone_batch_file_does_not_start(
    monkeypatch: pytest.MonkeyPatch, lone_shims: Path
) -> None:
    from omnigent.errors import OmnigentError
    from omnigent.harnesses.codex_native.app_server import build_codex_native_server
    from omnigent.inner.codex_executor import CodexExecutor
    from omnigent.runner.native.orchestration import _native_terminal_start_error_payload

    def build() -> None:
        build_codex_native_server(
            socket_path=lone_shims / "codex.sock",
            codex_home=lone_shims / "home",
            cwd=lone_shims,
            model=None,
            profile=None,
            bridge_dir=lone_shims / "bridge",
            ap_server_url=None,
            ap_auth_headers={},
        )

    with pytest.raises(OmnigentError) as refused:
        build()
    shown = _native_terminal_start_error_payload(refused.value, "Codex", session_id="conv_1")
    with pytest.raises(ImportError) as sdk_refused:
        CodexExecutor()
    for message in (shown["message"], str(sdk_refused.value)):
        assert "npm install -g @openai/codex@latest" in message[:200]
        assert str(lone_shims / "codex.cmd") in message and "runner log" not in message
    # Without any Codex the message is upstream's.
    (lone_shims / "codex.cmd").unlink()
    with pytest.raises(ImportError, match="on PATH"):
        build()


def test_readiness_does_not_call_a_lone_batch_file_installed(lone_shims: Path) -> None:
    from omnigent.harnesses.codex_native import main
    from omnigent.onboarding.harness_install import harness_cli_binary, harness_cli_installed

    assert main._codex_auth_unavailable_reason() == main.HARNESS_BINARY_MISSING
    for family in ("openai", "anthropic"):
        assert harness_cli_binary(family) is None and not harness_cli_installed(family)


def test_find_codex_cli_on_non_windows_returns_resolver_value_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``.cmd`` path is never shim-resolved off Windows."""
    from omnigent.inner import codex_executor as ce

    monkeypatch.setattr(codex_windows, "IS_WINDOWS", False)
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


def test_bridge_keeps_a_newer_login_that_the_users_codex_stores_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent import windows_file_locks

    refreshed = _login("account-1", "2026-12-10T08:00:00Z", "refreshed by the session")
    newest = _login("account-1", "2026-12-10T08:00:05Z", "refreshed by the user's codex")
    source, target = _homes(tmp_path, refreshed)
    replace, held = os.replace, [True]

    def store_newest_after_the_first_try(old: Path, new: Path) -> None:
        if held:
            held.clear()
            (source / "auth.json").write_text(newest, encoding="utf-8")
            raise PermissionError(13, "Access is denied")
        replace(old, new)

    monkeypatch.setattr(os, "replace", store_newest_after_the_first_try)
    monkeypatch.setattr(windows_file_locks, "_REPLACE_RETRY_SECONDS", 0)

    codex_windows.sync_private_credentials(target, source)

    assert (source / "auth.json").read_text(encoding="utf-8") == newest
    assert (target / "auth.json").read_text(encoding="utf-8") == refreshed
    assert [path.name for path in source.iterdir()] == ["auth.json"]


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

    monkeypatch.setattr(codex_windows, "IS_WINDOWS", True)
    monkeypatch.setattr(
        ce,
        "resolve_cli_binary",
        lambda name, **_kwargs: str(shim) if name == "codex" else None,
    )

    assert ce._find_codex_cli() == str(native)
