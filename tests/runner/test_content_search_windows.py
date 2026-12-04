"""Native Windows supplied-environment content-search transport regression."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from omnigent._platform import IS_WINDOWS
from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
from omnigent.inner.os_env import CallerProcessOSEnvironment, OSEnvironment, create_os_environment
from omnigent.runner.content_search import search_content
from omnigent.runner.environment_filesystem import _python_script_command
from omnigent.runner.python_probe import windows_python_argv
from omnigent.workspace_content_search import content_search_script


@pytest.mark.parametrize(("windows", "local"), [(True, True), (False, True), (True, False)])
@pytest.mark.asyncio
async def test_content_search_transport_follows_execution_environment(
    monkeypatch: pytest.MonkeyPatch, windows: bool, local: bool
) -> None:
    environment = Mock(spec=CallerProcessOSEnvironment if local else OSEnvironment)
    summary = {"stdout": '{"truncated": false, "warning": null}\n'}
    environment.shell = AsyncMock(return_value=summary)
    environment.launch_command = AsyncMock(return_value=summary)
    monkeypatch.setattr("omnigent.runner.content_search.IS_WINDOWS", windows)
    assert await search_content(environment, "needle") == {
        "matches": [],
        "truncated": False,
        "warning": None,
    }
    script = content_search_script("needle")
    if windows and local:
        environment.launch_command.assert_awaited_once_with(
            [sys.executable, "-I", "-X", "utf8", "-c", script],
            timeout=20,
            max_output=4 * 1024 * 1024,
        )
        environment.shell.assert_not_awaited()
    else:
        environment.shell.assert_awaited_once_with(
            _python_script_command(script), timeout=20, max_output=4 * 1024 * 1024
        )
        environment.launch_command.assert_not_awaited()


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows shell transport regression")
@pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep is required")
@pytest.mark.asyncio
async def test_windows_content_search_uses_supplied_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace with spaces"
    workspace.mkdir()
    nested = workspace / "répertoire"
    nested.mkdir()
    (nested / "sample.txt").write_text("😀 synthetic-marker\n", encoding="utf-8")
    environment = create_os_environment(
        OSEnvSpec(
            type="caller_process",
            cwd=str(workspace),
            sandbox=OSEnvSandboxSpec(type="none"),
        )
    )
    assert environment is not None
    try:
        probe = await environment.shell("echo synthetic-marker", timeout=5, max_output=4096)
        assert probe.get("exit_code") == 0, probe
        assert "synthetic-marker" in probe.get("stdout", ""), probe
        direct = await environment.launch_command(
            windows_python_argv(sys.executable, "print('synthetic-marker')"),
            timeout=5,
            max_output=4096,
        )
        assert direct.get("exit_code") == 0, direct
        assert "synthetic-marker" in direct.get("stdout", ""), direct
        result = await search_content(environment, "synthetic-marker")
        assert "error" not in result, result
        assert [(match["path"], match["line"]) for match in result["matches"]] == [
            ("répertoire/sample.txt", 1)
        ]
        assert result["matches"][0]["column"] == 4
    finally:
        environment.close()


def test_search_script_resolves_rg_from_path_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.runner import windows_content_search

    script = content_search_script("needle")
    if "rg_command" not in script:  # the registry patch is not applied off Windows
        script = windows_content_search.search_script(script)
    assert 'args = ["rg",' not in script
    namespace: dict[str, Any] = {}
    helper = script[script.index("def rg_command") : script.index("args = [rg_command()")]
    exec("import os" + chr(10) + helper, namespace)
    bindir, workdir = tmp_path / "bin", tmp_path / "work"
    bindir.mkdir()
    workdir.mkdir()
    (workdir / "rg.exe").write_bytes(b"")
    (bindir / "rg.exe").write_bytes(b"")
    monkeypatch.chdir(workdir)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(bindir)]))
    assert namespace["rg_command"]() == str(bindir / "rg.exe")
    monkeypatch.setenv("PATH", ".")
    assert namespace["rg_command"]() == "rg"
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath")  # set by the helper itself
