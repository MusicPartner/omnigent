"""Windows exec-launcher flavours produced by the sandbox launcher wrapper."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.inner.sandbox import SandboxPolicy, create_exec_launcher


def _policy() -> SandboxPolicy:
    return SandboxPolicy(
        backend_type="none",
        active=False,
        read_roots=None,
        write_roots=[],
        write_files=[],
        allow_network=True,
    )


@pytest.mark.windows_only(reason="upstream builds a WindowsPath before the launcher seam runs")
def test_nt_launcher_is_cmd_with_escaped_percent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OMNIGENT_WINDOWS_EXEC_LAUNCHER", raising=False)
    monkeypatch.setattr(os, "name", "nt")
    path = create_exec_launcher("100%-target", _policy())
    try:
        assert path.endswith(".cmd")
        raw = Path(path).read_bytes()
        assert raw.startswith(b"@echo off\r\n")
        assert b"\r\r\n" not in raw
        assert b"100%%-target" in raw
    finally:
        os.unlink(path)


def test_posix_launcher_is_unchanged() -> None:
    if os.name == "nt":
        pytest.skip("POSIX launcher")
    path = create_exec_launcher("/bin/true", _policy())
    try:
        assert path.endswith(".sh")
    finally:
        os.unlink(path)
