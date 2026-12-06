"""Windows counterparts of caller-process helper contracts that use POSIX shell syntax."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from tests.inner.test_os_env import _fail_next_request, _helper_env


@pytest.fixture(autouse=True)
def _cmd_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests use cmd.exe syntax; Windows otherwise runs PowerShell."""
    from omnigent.inner import windows_os_shell

    monkeypatch.setattr(windows_os_shell, "native_powershell", lambda: None)


@pytest.mark.skipif(sys.platform != "win32", reason="uses cmd.exe syntax for the agent shell")
def test_windows_mutation_send_failure_requires_an_explicit_retry(tmp_path: Path) -> None:
    """A failed send leaves delivery uncertain, so the mutation runs only when retried."""
    workspace = tmp_path.resolve()
    os_env = _helper_env(workspace, "none")
    try:
        assert asyncio.run(os_env.shell("exit /b 0")).get("exit_code") == 0
        first_helper = _fail_next_request(os_env, delivered=False)
        result = asyncio.run(os_env.shell("echo once>> marker.txt"))
        assert "may already have run" in result.get("error", ""), result
        assert not (workspace / "marker.txt").exists()
        assert os_env._helper._proc is None
        result = asyncio.run(os_env.shell("echo once>> marker.txt"))
        assert result.get("exit_code") == 0, result
        assert (workspace / "marker.txt").read_text() == "once\n"
        assert os_env._helper._proc is not first_helper
    finally:
        os_env.close()
