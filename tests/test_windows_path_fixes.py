"""Tests for the Windows path fixes in omnigent/windows_path_fixes.py."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent import windows_path_fixes as fixes
from omnigent._fork import patches
from omnigent.windows_exec import NO_CWD_SEARCH, path_only_cmd_argv

patches.install()

from omnigent.harnesses.antigravity_native import bridge as antigravity_bridge  # noqa: E402
from omnigent.harnesses.cursor_native import bridge as cursor_bridge  # noqa: E402
from omnigent.harnesses.devin_native import bridge as devin_bridge  # noqa: E402
from omnigent.harnesses.kiro_native import bridge as kiro_bridge  # noqa: E402
from omnigent.harnesses.qwen_native import bridge as qwen_bridge  # noqa: E402
from omnigent.server.routes import _workspace_validation as validation  # noqa: E402

BACKSLASH = chr(92)
WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="needs Windows CreateProcess")


def _drive_path(length: int) -> str:
    prefix = f"C:{BACKSLASH}"
    return prefix + "d" * (length - len(prefix))


def _unc_path(length: int) -> str:
    prefix = f"{BACKSLASH * 2}server{BACKSLASH}share{BACKSLASH}"
    return prefix + "d" * (length - len(prefix))


async def _validate(monkeypatch: pytest.MonkeyPatch, canonical: str) -> str:
    async def fake_stat(**_: Any) -> dict[str, Any]:
        return {"exists": True, "type": "directory", "canonical_path": canonical}

    monkeypatch.setattr(validation, "_ask_host_stat", fake_stat)

    class Registry:
        def get(self, _host_id: str) -> object:
            return object()

    return await validation.validate_workspace(
        host_registry=Registry(),  # type: ignore[arg-type]
        host_id="host-1",
        workspace="C:/work",
        spec_cwd=None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("build", [_drive_path, _unc_path], ids=["drive", "unc"])
async def test_workspace_at_limit_is_accepted(monkeypatch: pytest.MonkeyPatch, build: Any) -> None:
    path = build(fixes.MAX_WORKSPACE_PATH_LENGTH)
    assert await _validate(monkeypatch, path) == path


@pytest.mark.asyncio
@pytest.mark.parametrize("build", [_drive_path, _unc_path], ids=["drive", "unc"])
async def test_workspace_over_limit_is_rejected(
    monkeypatch: pytest.MonkeyPatch, build: Any
) -> None:
    path = build(fixes.MAX_WORKSPACE_PATH_LENGTH + 1)
    with pytest.raises(validation.WorkspaceValidationError, match=r"259 characters.*258"):
        await _validate(monkeypatch, path)


@pytest.mark.asyncio
async def test_long_posix_workspace_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    path = "/" + "d" * 400
    assert await _validate(monkeypatch, path) == path


@WINDOWS_ONLY
def test_limit_matches_createprocess_cwd() -> None:
    extended = BACKSLASH * 2 + "?" + BACKSLASH
    base = os.path.realpath(tempfile.mkdtemp(prefix="cwd"))
    try:
        for length, works in (
            (fixes.MAX_WORKSPACE_PATH_LENGTH, True),
            (fixes.MAX_WORKSPACE_PATH_LENGTH + 1, False),
        ):
            cwd = base + BACKSLASH + "d" * (length - len(base) - 1)
            os.makedirs(extended + cwd)
            if works:
                subprocess.run([sys.executable, "-c", "pass"], cwd=cwd, check=True)
            else:
                with pytest.raises(OSError, match="267"):
                    subprocess.run([sys.executable, "-c", "pass"], cwd=cwd, check=False)
    finally:
        shutil.rmtree(extended + base, ignore_errors=True)


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        ("acp:copilot-cli-conv-", "acp_copilot-cli-conv-"),
        ('a<b>c"d/e|f?g*h' + BACKSLASH + "i", "a_b_c_d_e_f_g_h_i"),
        ("claude-conv-", "claude-conv-"),
    ],
)
def test_log_prefix_is_sanitized(prefix: str, expected: str) -> None:
    assert fixes.safe_log_prefix(prefix) == expected


def test_create_process_log_path_has_no_stream_name(tmp_path: Path) -> None:
    from omnigent.process_logging import create_process_log_path

    path = create_process_log_path("harness", root=tmp_path, prefix="acp:copilot-cli-c1-")
    assert path.name.startswith("acp_copilot-cli-c1-")
    assert ":" not in path.name
    assert path.is_file()
    assert not (path.parent / "acp").exists()


def test_create_process_log_path_without_prefix(tmp_path: Path) -> None:
    from omnigent.process_logging import create_process_log_path

    assert create_process_log_path("harness", root=tmp_path).name.startswith("harness-")


def _collect_tmpdirs(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        if "TMPDIR" in value:
            found.append(value["TMPDIR"])
        for child in value.values():
            found.extend(_collect_tmpdirs(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(_collect_tmpdirs(child))
    return found


def _bridge_configs(bridge_dir: Path) -> list[Any]:
    return [
        antigravity_bridge.build_mcp_config(bridge_dir),
        cursor_bridge.build_mcp_config(bridge_dir),
        devin_bridge.build_devin_mcp_server(bridge_dir),
        kiro_bridge.build_kiro_mcp_config(bridge_dir),
        qwen_bridge.build_mcp_server_entry(bridge_dir),
    ]


@pytest.mark.parametrize(
    ("is_windows", "env_tmpdir", "expected"),
    [
        (True, None, tempfile.gettempdir()),
        (False, None, "/tmp"),
        (True, "custom-tmp", "custom-tmp"),
    ],
    ids=["windows-default", "posix-default", "windows-custom"],
)
def test_bridge_relay_tmpdir(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    is_windows: bool,
    env_tmpdir: str | None,
    expected: str,
) -> None:
    if env_tmpdir is None:
        monkeypatch.delenv("TMPDIR", raising=False)
    else:
        monkeypatch.setenv("TMPDIR", env_tmpdir)
    monkeypatch.setattr(fixes, "IS_WINDOWS", is_windows)
    for config in _bridge_configs(tmp_path):
        assert _collect_tmpdirs(config) == [expected]


_MINT_TOKEN_LINE = '"{0}" /s /c "{2}"'.format(*path_only_cmd_argv("mint-token"))


def test_shell_argv_rewrite(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fixes, "IS_WINDOWS", True)
    assert fixes._windows_shell_argv(["/bin/sh", "-c", "mint-token"]) == _MINT_TOKEN_LINE
    assert fixes._windows_shell_argv(["git", "status"]) == ["git", "status"]
    monkeypatch.setattr(fixes, "IS_WINDOWS", False)
    assert fixes._windows_shell_argv(["/bin/sh", "-c", "x"]) == ["/bin/sh", "-c", "x"]


def test_bedrock_auth_command_uses_windows_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.harnesses.claude_native import main as claude_main

    seen: list[Any] = []

    def fake_run(args: Any, **_: Any) -> Any:
        seen.append(args)
        return SimpleNamespace(stdout="", returncode=0)

    monkeypatch.setattr(fixes, "IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "run", fake_run)
    family = SimpleNamespace(api_key=None, auth_command="mint-token")
    entry = SimpleNamespace(name="bedrock", family=lambda _name: family)
    claude_main._bedrock_config_for_native_claude(entry)  # type: ignore[arg-type]
    assert seen == [_MINT_TOKEN_LINE]


@WINDOWS_ONLY
def test_a_bedrock_auth_command_keeps_its_double_quotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.harnesses.claude_native import main as claude_main

    tool = tmp_path / "Program Files" / "get token.cmd"
    tool.parent.mkdir()
    tool.write_text("@echo minted-%~1\n", encoding="utf-8")
    monkeypatch.delenv(NO_CWD_SEARCH, raising=False)
    for command in (f'"{tool}" a', f'"{tool}" "a"', f'"{tool}" a | findstr "minted"'):
        family = SimpleNamespace(
            api_key=None,
            auth_command=command,
            base_url="https://api.example.test",
            default_model="test-model",
        )
        entry = SimpleNamespace(name="bedrock", family=lambda _name, family=family: family)
        config = claude_main._bedrock_config_for_native_claude(entry)  # type: ignore[arg-type]
        assert config is not None, command
        assert config.env["AWS_BEARER_TOKEN_BEDROCK"] == "minted-a"


def test_git_fixed_configuration_uses_null_device() -> None:
    from omnigent.host.workspace_git import runner

    assert f"core.hooksPath={os.devnull}" in runner._FIXED_CONFIGURATION
    assert "core.pager=cat" in runner._FIXED_CONFIGURATION


def test_clone_uses_null_device_hooks_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnigent import cli

    seen: list[list[str]] = []

    def fake_run(args: Any, **_: Any) -> Any:
        seen.append(list(args))
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    cli._clone_github_source("https://example.com/org/repo.git", None, tmp_path / "dest")
    assert f"core.hooksPath={os.devnull}" in seen[0]


def test_latest_cli_log_falls_back_to_hard_link(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnigent import cli_diagnostics

    log_path = tmp_path / "cli-1.log"
    log_path.write_text("log", encoding="utf-8")

    def deny_symlink(self: Path, *_: Any, **__: Any) -> None:
        raise OSError("symlink privilege not held")

    monkeypatch.setattr(fixes.windows_links, "IS_WINDOWS", True)
    monkeypatch.setattr(fixes, "IS_WINDOWS", True)
    monkeypatch.setattr(Path, "symlink_to", deny_symlink)
    cli_diagnostics._update_latest_symlink(tmp_path, log_path)
    latest = tmp_path / "latest-cli.log"
    assert latest.read_text(encoding="utf-8") == "log"
    assert os.path.samefile(latest, log_path)


@pytest.mark.parametrize("is_windows", [True, False])
def test_skill_resource_paths_use_forward_slashes_only_on_windows(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool
) -> None:
    """Nested resource paths keep ``/`` on POSIX and become ``/`` on Windows."""
    monkeypatch.setattr(fixes, "IS_WINDOWS", is_windows)
    native = ["EXTRA.md", "references" + BACKSLASH + "style-guide.md"]
    wrapped = fixes.wrap_skill_resource_paths(lambda _skill: list(native))

    expected = ["EXTRA.md", "references/style-guide.md"] if is_windows else native
    assert wrapped(object()) == expected


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("sqlite:////c/Users/me/chat.db", "sqlite:///c:/Users/me/chat.db"),
        ("sqlite+pysqlite:////D/data/chat.db", "sqlite+pysqlite:///D:/data/chat.db"),
        ("sqlite:///C:/Users/me/chat.db", "sqlite:///C:/Users/me/chat.db"),
        ("sqlite:////data/chat.db", "sqlite:////data/chat.db"),
        ("postgresql://host/c/db", "postgresql://host/c/db"),
        (None, None),
    ],
)
def test_git_bash_sqlite_address_names_the_drive_on_windows(
    monkeypatch: pytest.MonkeyPatch, address: str | None, expected: str | None
) -> None:
    def resolve() -> dict[str, Any]:
        return {"database_uri": address, "conversation_database_uri": address}

    monkeypatch.setattr(fixes, "IS_WINDOWS", True)
    assert set(fixes.wrap_server_configuration(resolve)().values()) == {expected}
    monkeypatch.setattr(fixes, "IS_WINDOWS", False)
    assert set(fixes.wrap_server_configuration(resolve)().values()) == {address}


def test_wheel_build_files_default_to_the_windows_temp_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[dict[str, Any]] = []
    module = SimpleNamespace(
        DEFAULT_WHEELS_TGZ="/tmp/wheels.tgz", DEFAULT_BUILD_LOG="/tmp/build.log"
    )
    monkeypatch.setattr(fixes, "IS_WINDOWS", True)
    monkeypatch.setattr(fixes.tempfile, "gettempdir", lambda: str(tmp_path))
    wrapped = fixes.wrap_build_wheels(lambda root, **kwargs: seen.append(kwargs), module)

    wrapped(tmp_path)
    wrapped(tmp_path, build_log=tmp_path / "own.log")

    assert seen == [
        {"tgz_path": tmp_path / "wheels.tgz", "build_log": tmp_path / "build.log"},
        {"tgz_path": tmp_path / "wheels.tgz", "build_log": tmp_path / "own.log"},
    ]
