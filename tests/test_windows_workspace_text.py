"""File viewer, diffs, coding tools and the launcher keep Swedish characters intact."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from omnigent import workspace_fs
from omnigent.client_tools import coding
from omnigent.inner import windows_sandbox_launcher

SWEDISH = "Räksmörgås åäö"


def test_viewer_serves_cp1252_as_utf8_text() -> None:
    file = workspace_fs._cap_file_bytes("a.txt", f"{SWEDISH}\n".encode("cp1252"))
    assert file.is_text
    assert file.data.decode("utf-8") == f"{SWEDISH}\n"


def test_viewer_strips_a_utf8_bom_and_keeps_binary_binary() -> None:
    file = workspace_fs._cap_file_bytes("a.txt", b"\xef\xbb\xbf" + SWEDISH.encode())
    assert file.data == SWEDISH.encode()
    assert not workspace_fs._cap_file_bytes("a.bin", b"\x89PNG\r\n\x1a\n\x81").is_text


def test_diff_after_text_is_decoded_as_cp1252(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Registry:
        def get_changed_file(self, session_id: str, path: str) -> dict[str, str]:
            return {"status": "modified"}

        def get_baseline(self, path: str) -> str:
            return "old"

    (tmp_path / "a.txt").write_bytes(f"{SWEDISH}\n".encode("cp1252"))
    reader = workspace_fs.WorkspaceReader.__new__(workspace_fs.WorkspaceReader)
    monkeypatch.setattr(
        workspace_fs.WorkspaceReader, "_registry", property(lambda self: Registry())
    )
    reader._resolve = lambda rel: tmp_path / rel  # type: ignore[method-assign]
    assert reader.diff("s", "a.txt")["after"] == f"{SWEDISH}\n"


def test_coding_tools_edit_cp1252_without_uncaught_errors(tmp_path: Path) -> None:
    target = tmp_path / "ansi.txt"
    target.write_bytes(f"{SWEDISH}\r\nfoo\r\n".encode("cp1252"))
    assert "Räksmörgås" in coding.Read(str(target))
    assert "Replaced 1" in coding.Edit(str(target), "foo", "bar")
    assert target.read_bytes() == f"{SWEDISH}\r\nbar\r\n".encode("cp1252")
    assert "Error" in coding.Edit(str(target), "bar", chr(0x4E2D))
    assert target.read_bytes() == f"{SWEDISH}\r\nbar\r\n".encode("cp1252")


def test_coding_write_keeps_lf_and_reports_binary(tmp_path: Path) -> None:
    target = tmp_path / "new.txt"
    assert "Successfully" in coding.Write(str(target), "a\nb\n")
    assert target.read_bytes() == b"a\nb\n"
    blob = tmp_path / "blob.bin"
    blob.write_bytes(b"\x00\x01")
    assert coding.Read(str(blob)).startswith("Error reading")
    assert coding.Edit(str(blob), "a", "b").startswith("Error reading")


@pytest.mark.skipif(sys.platform != "win32", reason="runs the generated .cmd with cmd.exe")
def test_sandbox_launcher_cmd_runs_with_non_ascii_interpreter_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "Åsa Öberg" / "Räksmörgås"
    directory.mkdir(parents=True)
    interpreter = directory / "python.exe"
    shutil.copy(sys.executable, interpreter)
    venv_config = Path(sys.prefix) / "pyvenv.cfg"
    if venv_config.is_file():
        # A venv's python.exe is a launcher that needs its pyvenv.cfg beside it.
        shutil.copy(venv_config, directory / "pyvenv.cfg")
    monkeypatch.setattr(sys, "executable", str(interpreter))
    source = tmp_path / "launcher"
    source.write_text("#!/bin/sh\nprint('ok')\n", encoding="utf-8")
    monkeypatch.setenv("OMNIGENT_WINDOWS_EXEC_LAUNCHER", "cmd")
    create = windows_sandbox_launcher.wrap_exec_launcher(lambda *args, **kwargs: str(source))
    completed = subprocess.run([create(sandbox=None)], capture_output=True, check=False)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == b"ok"
