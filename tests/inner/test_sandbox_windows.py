"""Native Windows exec-launcher tests kept beside the upstream sandbox suite."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest

from omnigent.inner.sandbox import SandboxPolicy, create_exec_launcher


def _noop_policy() -> SandboxPolicy:
    """Return an inactive policy so the launcher needs no kernel sandbox."""
    return SandboxPolicy(
        backend_type="none",
        active=False,
        read_roots=None,
        write_roots=[],
        write_files=[],
        allow_network=True,
    )


@pytest.mark.skipif(os.name != "nt", reason="native Windows batch launcher")
def test_exec_launcher_windows_cmd_preserves_safe_argv_and_crlf(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launcher_dir = tmp_path / "launchers space 日本"
    launcher_dir.mkdir()
    monkeypatch.setattr("omnigent.inner.sandbox.tempfile.tempdir", str(launcher_dir))
    monkeypatch.delenv("OMNIGENT_WINDOWS_EXEC_LAUNCHER", raising=False)
    monkeypatch.delenv("OMNIGENT_SANDBOX_STRACE", raising=False)
    recorder = tmp_path / "record.py"
    recorder.write_text(
        "import json, pathlib, sys\n"
        "pathlib.Path(sys.argv[1]).write_text(json.dumps(sys.argv[2:]), encoding='utf-8')\n"
        "raise SystemExit(37)\n",
        encoding="utf-8",
    )
    output = tmp_path / "argv.json"
    arguments = ["hello world", "", "café", "日本語", "a!b", 'a"b', '{"key":"value"}']
    wrapper = pathlib.Path(create_exec_launcher(sys.executable, _noop_policy()))
    try:
        data = wrapper.read_bytes()
        assert data.startswith(b"@echo off\r\n") and data.endswith(b"\r\n")
        assert b"\n" not in data.replace(b"\r\n", b"")
        result = subprocess.run(
            [str(wrapper), str(recorder), str(output), *arguments],
            cwd=tmp_path,
            env={
                **os.environ,
                "HOME": str(tmp_path),
                "USERPROFILE": str(tmp_path),
                "OMNIGENT_CONFIG_HOME": str(tmp_path / "config"),
                "OMNIGENT_DATA_DIR": str(tmp_path / "data"),
                "PYTHONUTF8": "1",
            },
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        assert result.returncode == 37, result.stderr
        assert json.loads(output.read_text(encoding="utf-8")) == arguments
    finally:
        wrapper.unlink(missing_ok=True)
