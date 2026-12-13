"""Fork-owned Windows variants of the Cursor native ``hooks.json`` tests.

On Windows the stop hook command names paths with forward slashes and uses
native shell quoting, so the upstream POSIX assertions are skipped there.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

import pytest

from omnigent.harnesses.cursor_native import bridge as cursor_native_bridge


class TestHooksConfigWindows:
    def test_build_hooks_config_quotes_spaced_paths(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from omnigent.native import shell as native_shell

        monkeypatch.setattr(native_shell, "IS_WINDOWS", False)
        cfg = cursor_native_bridge.build_hooks_config(
            PurePosixPath("/tmp/dir with space"), python_executable="/usr/bin/python3"
        )
        command = cfg["hooks"]["stop"][0]["command"]
        # A shell-quoted path keeps the spaced bridge dir a single argv token.
        assert "'/tmp/dir with space'" in command

    def test_build_hooks_config_uses_native_windows_shell_quoting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from omnigent.native import shell as native_shell

        monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
        cfg = cursor_native_bridge.build_hooks_config(
            Path(r"C:\Users\test\Omnigent Native\bridge"),
            python_executable=r"C:\Program Files\Python312\python.exe",
        )
        command = cfg["hooks"]["stop"][0]["command"]

        assert "'" not in command
        assert "C:/Program Files/Python312/python.exe" in command
        assert "C:/Users/test/Omnigent Native/bridge" in command

    def test_write_hooks_config_writes_project_scoped_file(self, tmp_path: Path) -> None:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        bridge_dir = tmp_path / "bridge"
        path = cursor_native_bridge.write_hooks_config(workspace, bridge_dir)
        assert path == workspace / ".cursor" / "hooks.json"
        payload = json.loads(path.read_text())
        assert payload["hooks"]["stop"][0]["command"].endswith(bridge_dir.as_posix())
        # No leftover temp file from the atomic write.
        assert not (workspace / ".cursor" / "hooks.json.tmp").exists()

    def test_write_hooks_config_replaces_stale_usage_hook(self, tmp_path: Path) -> None:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        cursor_native_bridge.write_hooks_config(workspace, tmp_path / "bridge-old")
        path = cursor_native_bridge.write_hooks_config(workspace, tmp_path / "bridge-new")

        payload = json.loads(path.read_text())
        usage_commands = [
            entry["command"]
            for entry in payload["hooks"]["stop"]
            if "omnigent.harnesses.cursor_native.usage" in entry["command"]
        ]
        # Relaunching must not accumulate recorders pointing at dead bridge dirs.
        assert len(usage_commands) == 1
        assert usage_commands[0].endswith((tmp_path / "bridge-new").as_posix())
