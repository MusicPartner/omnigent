"""Windows exec-launcher flavours produced by the sandbox launcher wrapper."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.inner import windows_sandbox_launcher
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


_REFUSED = (
    "Windows launcher: the native exec launcher is unavailable and the .cmd launcher "
    "forwards arguments through cmd.exe, which would interpret metacharacters. Set "
    "OMNIGENT_WINDOWS_EXEC_LAUNCHER=cmd only if every forwarded argument is trusted"
)
_UNSIGNED = " (Windows launcher: native asset release signing/review gate is unresolved)"


@pytest.mark.parametrize("selector", [None, "", "auto", "native", "native-dev"])
@pytest.mark.parametrize(
    ("snapshot", "message"), [("", _REFUSED + _UNSIGNED), ("{}", _REFUSED)], ids=["plain", "env"]
)
def test_launcher_is_refused_unless_cmd_is_chosen(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    selector: str | None,
    snapshot: str,
    message: str,
) -> None:
    """cmd.exe forwarding needs an explicit choice; a refusal leaves no file behind."""
    rendered = tmp_path / "launcher.py"
    line = f"# omnigent-launcher-env-v1:{snapshot}\n" if snapshot else ""
    rendered.write_text(f"#!python\npass\n{line}", encoding="utf-8")
    if selector is None:
        monkeypatch.delenv("OMNIGENT_WINDOWS_EXEC_LAUNCHER", raising=False)
    else:
        monkeypatch.setenv("OMNIGENT_WINDOWS_EXEC_LAUNCHER", selector)
    create = windows_sandbox_launcher.wrap_exec_launcher(lambda: str(rendered))
    with monkeypatch.context() as patch:
        patch.setattr(os, "name", "nt")
        with pytest.raises(OSError) as refusal:
            create()
    assert str(refusal.value) == message
    assert not rendered.exists()


@pytest.mark.windows_only(reason="upstream builds a WindowsPath before the launcher seam runs")
def test_unknown_launcher_selector_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNIGENT_WINDOWS_EXEC_LAUNCHER", "bat")
    monkeypatch.setattr(os, "name", "nt")
    with pytest.raises(OSError, match="unknown OMNIGENT_WINDOWS_EXEC_LAUNCHER"):
        create_exec_launcher("target", _policy())
