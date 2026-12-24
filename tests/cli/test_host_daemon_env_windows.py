"""PYTHONUTF8 default for the detached host daemon."""

from __future__ import annotations

import subprocess
import sys

import pytest

from omnigent import cli
from omnigent.cli import _build_host_daemon_env


@pytest.mark.parametrize("server_url", [None, "https://example.com"])
def test_windows_daemon_stdio_defaults_to_utf8(
    monkeypatch: pytest.MonkeyPatch,
    server_url: str | None,
) -> None:
    """Detached Windows host logs render Unicode status glyphs."""
    monkeypatch.setattr(cli, "IS_WINDOWS", True)
    monkeypatch.delenv("PYTHONUTF8", raising=False)
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")

    env = _build_host_daemon_env(server_url=server_url)

    assert env["PYTHONUTF8"] == "1"
    assert "PYTHONIOENCODING" not in env


def test_windows_daemon_keeps_explicit_user_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "IS_WINDOWS", True)
    monkeypatch.setenv("PYTHONUTF8", "0")

    assert _build_host_daemon_env(server_url=None)["PYTHONUTF8"] == "0"


def test_posix_daemon_env_matches_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    """POSIX does not inject UTF-8 mode into the daemon."""
    monkeypatch.setattr(cli, "IS_WINDOWS", False)
    monkeypatch.delenv("PYTHONUTF8", raising=False)

    assert "PYTHONUTF8" not in _build_host_daemon_env(server_url=None)


def test_the_command_line_starts_without_the_terminal_code() -> None:
    script = "import sys, omnigent.cli; print('omnigent.terminals.psmux' in sys.modules)"
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True, timeout=120
    )
    assert result.stdout.split() == ["False"]
