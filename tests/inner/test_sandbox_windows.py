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
    monkeypatch.setenv("OMNIGENT_WINDOWS_EXEC_LAUNCHER", "cmd")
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


@pytest.mark.windows_only(reason="upstream builds a WindowsPath before the launcher seam runs")
def test_default_launcher_refuses_cmd_when_native_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing native launcher must not silently fall back to cmd.exe forwarding."""
    from omnigent.inner import windows_exec_launcher

    def unavailable(*_args: object, **_kwargs: object) -> str:
        raise OSError("asset missing")

    monkeypatch.delenv("OMNIGENT_WINDOWS_EXEC_LAUNCHER", raising=False)
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(windows_exec_launcher, "create_native_exec_launcher", unavailable)
    with pytest.raises(OSError, match="metacharacters"):
        create_exec_launcher("target", _policy())


@pytest.mark.windows_only(reason="upstream builds a WindowsPath before the launcher seam runs")
def test_default_launcher_is_the_native_one(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.inner import windows_exec_launcher

    monkeypatch.delenv("OMNIGENT_WINDOWS_EXEC_LAUNCHER", raising=False)
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(
        windows_exec_launcher, "create_native_exec_launcher", lambda *_a, **_k: "native.exe"
    )
    assert create_exec_launcher("target", _policy()) == "native.exe"


@pytest.mark.windows_only(reason="upstream builds a WindowsPath before the launcher seam runs")
def test_unknown_launcher_selector_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNIGENT_WINDOWS_EXEC_LAUNCHER", "bat")
    monkeypatch.setattr(os, "name", "nt")
    with pytest.raises(OSError, match="unknown OMNIGENT_WINDOWS_EXEC_LAUNCHER"):
        create_exec_launcher("target", _policy())
