"""psmux terminals are owner-claimed, swept when orphaned and always killed on close."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.inner import terminal as terminal_mod
from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec, TerminalEnvSpec
from omnigent.inner.terminal import TerminalInstance
from omnigent.native import owner_claim
from omnigent.terminals import psmux as psmux_module
from omnigent.terminals.backend import PsmuxTerminalMuxBackend

# The sweep also checks the psmux version; keep that out of the tests that fake subprocess.run.
_REAL_VERSION_CHECK = psmux_module.warn_if_psmux_outdated


@pytest.fixture(autouse=True)
def _no_psmux_version_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(psmux_module, "warn_if_psmux_outdated", lambda: None)
    monkeypatch.setattr(psmux_module, "psmux_executable", lambda: "psmux")


_CLAIM_FILE = "psmux-owner.pid"


def _dead_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def _instance_dir(root: Path, name: str, pid: int | None) -> Path:
    path = root / f"omnigent-terminal-{name}"
    path.mkdir()
    if pid is not None:
        # Use the real claim format (boot id on Linux), then name the chosen owner pid.
        owner_claim.write_owner_claim(path, filename=_CLAIM_FILE)
        claim_file = path / _CLAIM_FILE
        lines = claim_file.read_text(encoding="utf-8").splitlines()
        claim_file.write_text("\n".join([str(pid), *lines[1:]]) + "\n", encoding="utf-8")
    return path


def _spec(cwd: Path) -> TerminalEnvSpec:
    return TerminalEnvSpec(
        command="cmd.exe",
        os_env=OSEnvSpec(
            type="caller_process", cwd=str(cwd), sandbox=OSEnvSandboxSpec(type="none")
        ),
    )


def _backend(monkeypatch: pytest.MonkeyPatch) -> PsmuxTerminalMuxBackend:
    backend = PsmuxTerminalMuxBackend()
    monkeypatch.setattr(backend, "validate_available", lambda: None)
    return backend


def _sweep_env(monkeypatch: pytest.MonkeyPatch, root: Path, run: Any) -> None:
    monkeypatch.setattr(terminal_mod, "_terminals_tmp_root", lambda: root)
    monkeypatch.setattr(terminal_mod, "IS_WINDOWS", True)
    monkeypatch.setattr(terminal_mod, "_tmux_available", lambda: False)
    monkeypatch.setattr(psmux_module.subprocess, "run", run)


def test_psmux_create_records_owner_claim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A crashed owner must be provable later, so create() records it."""
    instance, _ = _backend(monkeypatch).create("shell", "s1", _spec(tmp_path))
    try:
        claim = owner_claim.read_owner_claim(instance.private_dir, filename=_CLAIM_FILE)
        assert claim is not None
        assert claim.pid == os.getpid()
    finally:
        shutil.rmtree(instance.private_dir, ignore_errors=True)


def test_psmux_sweep_kills_only_dead_owner_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def run(argv: list[str], **kwargs: Any) -> Any:
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stderr=b"")

    _sweep_env(monkeypatch, tmp_path, run)
    dead = _instance_dir(tmp_path, "dead", _dead_pid())
    live = _instance_dir(tmp_path, "live", os.getpid())
    unmarked = _instance_dir(tmp_path, "old", None)

    assert terminal_mod.reap_orphaned_terminals() == 1

    assert [argv for argv, _ in calls] == [
        ["psmux", "-S", str(dead / "psmux.sock"), "kill-server"]
    ]
    assert calls[0][1]["timeout"] == terminal_mod._REAP_KILL_TIMEOUT_S
    assert not dead.exists()
    assert live.exists()
    assert unmarked.exists()


def test_psmux_sweep_preserves_dir_when_kill_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(argv: list[str], **kwargs: Any) -> Any:
        return SimpleNamespace(returncode=1, stderr=b"access denied")

    _sweep_env(monkeypatch, tmp_path, run)
    dead = _instance_dir(tmp_path, "dead", _dead_pid())

    assert terminal_mod.reap_orphaned_terminals() == 0
    assert dead.exists()


def test_psmux_sweep_reaps_dir_whose_server_is_already_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(argv: list[str], **kwargs: Any) -> Any:
        return SimpleNamespace(
            returncode=1, stderr=f"psmux: no server running on {argv[2]}\r\n".encode()
        )

    _sweep_env(monkeypatch, tmp_path, run)
    dead = _instance_dir(tmp_path, "dead", _dead_pid())

    assert terminal_mod.reap_orphaned_terminals() == 1
    assert not dead.exists()


def test_posix_sweep_does_not_touch_psmux_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(argv: list[str], **kwargs: Any) -> Any:
        raise AssertionError(f"unexpected kill {argv}")

    _sweep_env(monkeypatch, tmp_path, run)
    monkeypatch.setattr(terminal_mod, "IS_WINDOWS", False)
    dead = _instance_dir(tmp_path, "dead", _dead_pid())

    assert terminal_mod.reap_orphaned_terminals() == 0
    assert dead.exists()


async def test_psmux_close_kills_server_when_not_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retained dead pane leaves a server although running is False."""
    instance, _ = _backend(monkeypatch).create("shell", "s1", _spec(tmp_path))
    seen: list[tuple[str, ...]] = []

    async def fake_tmux(*args: str) -> None:
        seen.append(args)

    monkeypatch.setattr(instance, "_tmux", fake_tmux)
    instance.running = False

    await instance.close()

    assert seen == [("kill-server",)]


async def test_tmux_close_without_server_still_skips_kill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private_dir = tmp_path / "priv"
    private_dir.mkdir()
    instance = TerminalInstance(
        name="shell",
        session_key="s1",
        socket_path=private_dir / "tmux.sock",
        private_dir=private_dir,
        os_env=None,
        command="sh",
    )
    seen: list[tuple[str, ...]] = []

    async def fake_tmux(*args: str) -> None:
        seen.append(args)

    monkeypatch.setattr(instance, "_tmux", fake_tmux)
    instance.running = False

    await instance.close()

    assert seen == []


def _psmux_alive(sock: Path) -> bool:
    probe = subprocess.run(
        ["psmux", "-S", str(sock), "has-session", "-t", sock.parent.name],
        capture_output=True,
        check=False,
        timeout=15,
    )
    return probe.returncode == 0


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows psmux test")
@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
async def test_windows_psmux_sweep_reaps_crashed_owner_and_spares_foreign(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real servers: the dead-owner one is reaped, the live-owner one survives."""
    data_dir = tmp_path / "psmux-data"
    data_dir.mkdir()
    monkeypatch.setenv("PSMUX_DATA_DIR", str(data_dir))
    monkeypatch.setenv("PSMUX_NO_WARM", "1")
    monkeypatch.setattr(terminal_mod, "_terminals_tmp_root", lambda: tmp_path)
    owned = _instance_dir(tmp_path, "owned", _dead_pid())
    foreign = _instance_dir(tmp_path, "foreign", os.getpid())
    started: list[Path] = []

    try:
        for entry in (owned, foreign):
            sock = entry / "psmux.sock"
            started.append(sock)
            subprocess.run(
                ["psmux", "-S", str(sock), "new-session", "-d", "-s", entry.name, "cmd.exe"],
                check=True,
                capture_output=True,
                timeout=30,
            )
        for _ in range(50):
            if all(_psmux_alive(s) for s in started):
                break
            await asyncio.sleep(0.2)
        assert all(_psmux_alive(s) for s in started)

        assert terminal_mod.reap_orphaned_terminals() == 1

        assert not owned.exists()
        assert foreign.exists()
        assert _psmux_alive(foreign / "psmux.sock")
        assert not _psmux_alive(started[0])
    finally:
        for sock in started:
            subprocess.run(
                ["psmux", "-S", str(sock), "kill-server"],
                check=False,
                capture_output=True,
                timeout=30,
            )


@pytest.mark.parametrize(
    ("list_panes", "exists"),
    [
        ((1, b"psmux: no server running on C:/t/psmux.sock"), False),
        ((1, b"psmux: connection timed out"), None),
        ((0, b""), None),
    ],
)
def test_silent_has_session_failure_is_settled_by_list_panes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    list_panes: tuple[int, bytes],
    exists: bool | None,
) -> None:
    """psmux's has-session exits 1 without a reason, for a dead and for a busy server."""
    import omnigent.cli  # noqa: F401  (installs the fork patches)

    instance, _ = _backend(monkeypatch).create("shell", "s1", _spec(tmp_path))
    monkeypatch.setattr(terminal_mod, "IS_WINDOWS", True)

    def run(cmd: list[str], **_: Any) -> SimpleNamespace:
        returncode, stderr = (1, b"") if "has-session" in cmd else list_panes
        return SimpleNamespace(returncode=returncode, stdout=b"", stderr=stderr)

    monkeypatch.setattr(terminal_mod.subprocess, "run", run)

    assert instance._tmux_session_exists_sync() is exists


@pytest.mark.parametrize(
    ("detail", "gone"),
    [
        ("psmux: no server running on session 'omnigent-claude-main-1'", True),
        ("psmux: can't find session: omnigent-claude-main-1", True),
        ("psmux: access denied", False),
    ],
)
def test_prefixed_psmux_errors_report_the_target_gone(
    monkeypatch: pytest.MonkeyPatch, detail: str, gone: bool
) -> None:
    # Unrecognised, a dead psmux server left liveness unknown and was probed every second.
    import omnigent.cli  # noqa: F401  (installs the fork patches)
    from omnigent.inner import terminal

    monkeypatch.setattr(terminal, "IS_WINDOWS", True)

    assert terminal._tmux_reports_target_gone(detail) is gone


@pytest.mark.parametrize(
    ("output", "version", "warned"),
    [
        ("tmux 3.3.8\npsmux 3.3.8 (66cf613 2026-08-18)\n", (3, 3, 8), True),
        ("tmux 3.4.0\n", (3, 4, 0), False),
        ("unexpected\n", None, False),
    ],
)
def test_outdated_psmux_is_reported_once(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    output: str,
    version: tuple[int, int, int] | None,
    warned: bool,
) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, output, "")

    monkeypatch.setattr(psmux_module.subprocess, "run", fake_run)
    _REAL_VERSION_CHECK.cache_clear()
    try:
        assert _REAL_VERSION_CHECK() == version
        assert _REAL_VERSION_CHECK() == version
    finally:
        _REAL_VERSION_CHECK.cache_clear()

    assert len(calls) == 1  # once per process
    assert ("winget upgrade" in caplog.text) is warned


@pytest.mark.parametrize("windows", [True, False])
async def test_query_reply_probe_is_skipped_on_windows(
    monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    # The probe's pane runs /bin/sh, stty and cat; on psmux it only timed out after 2 s.
    import omnigent._platform as platform
    from omnigent._fork.windows_terminals import _tmux_answered_queries

    probed: list[str] = []

    async def probe(tmux: str, client_env: Any) -> frozenset[str]:
        probed.append(tmux)
        return frozenset({"da1"})

    monkeypatch.setattr(platform, "IS_WINDOWS", windows)
    answered = await _tmux_answered_queries(probe, None)("tmux", {})

    assert answered == (None if windows else frozenset({"da1"}))
    assert probed == ([] if windows else ["tmux"])
