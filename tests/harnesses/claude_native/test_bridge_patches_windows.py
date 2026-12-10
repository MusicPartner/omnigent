"""Behaviour of the fork wrappers applied to the Claude native bridge."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent import windows_file_locks
from omnigent._fork import patches
from omnigent.harnesses.claude_native import bridge

patches.install()


def test_pin_runner_tmpdir_is_skipped_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge, "IS_WINDOWS", True)
    assert bridge._pin_runner_tmpdir("cmd") == "cmd"
    monkeypatch.setattr(bridge, "IS_WINDOWS", False)
    assert bridge._pin_runner_tmpdir("cmd").startswith("env TMPDIR=")


def test_write_tmux_target_clears_the_prompt_ready_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path)
    (tmp_path / bridge._PROMPT_READY_FILE).touch()
    bridge.write_tmux_target(tmp_path, socket_path=Path("/tmp/s"), tmux_target="main")
    assert not (tmp_path / bridge._PROMPT_READY_FILE).exists()


@pytest.mark.parametrize(("file_token", "kept"), [("mine", False), ("other", True)])
def test_relay_close_unlinks_only_for_the_owning_token(
    tmp_path: Path, file_token: str, kept: bool
) -> None:
    relay_file = tmp_path / bridge._TOOL_RELAY_FILE
    relay_file.write_text(json.dumps({"url": "http://h:1", "token": file_token}))
    httpd = SimpleNamespace(shutdown=lambda: None, server_close=lambda: None)
    relay = bridge.ClaudeNativeToolRelay(
        bridge_dir=tmp_path,
        httpd=httpd,  # type: ignore[arg-type]
        advertised_url="http://h:1",
        relay_info={"url": "http://h:1", "token": "mine"},
        tool_executor=lambda *_a, **_k: None,  # type: ignore[arg-type]
        closed=threading.Event(),
        managed_memory_tools=frozenset(),
    )
    relay.close()
    assert relay_file.exists() is kept
    assert relay._advertised_url == "http://h:1"


def test_write_tmux_target_secures_the_dir_before_clearing_the_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / bridge._PROMPT_READY_FILE
    marker.touch()

    def _refuse(_target: Path) -> None:
        raise PermissionError("insecure bridge dir")

    monkeypatch.setattr(bridge, "_ensure_secure_dir", _refuse)
    with pytest.raises(PermissionError):
        bridge.write_tmux_target(tmp_path, socket_path=Path("/tmp/s"), tmux_target="main")
    assert marker.exists()


def test_run_claude_native_reads_the_default_command_at_call_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.harnesses.claude_native import main

    seen: list[str] = []
    wrapped = main.run_claude_native
    original = getattr(wrapped, patches._ORIGINAL_ATTR)
    monkeypatch.setattr(main, "_DEFAULT_CLAUDE_COMMAND", "first-claude")
    from omnigent.harnesses.claude_native import windows_launch

    probe = windows_launch.wrap_run_claude_native(lambda **kw: seen.append(kw["command"]), main)
    probe(command="  ")
    monkeypatch.setattr(main, "_DEFAULT_CLAUDE_COMMAND", "second-claude")
    probe(command="")
    assert seen == ["first-claude", "second-claude"]
    assert original is not wrapped


def test_claude_json_write_retries_a_blocked_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / ".claude.json"
    target.write_text("{}", encoding="utf-8")
    real_replace = windows_file_locks.os.replace
    failures = iter([True, True])

    def flaky_replace(source: str, destination: Path) -> None:
        if next(failures, False):
            raise PermissionError(5, "Access is denied")
        real_replace(source, destination)

    monkeypatch.setattr(bridge, "IS_WINDOWS", True, raising=False)
    monkeypatch.setattr(windows_file_locks, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_file_locks.os, "replace", flaky_replace)
    monkeypatch.setattr(windows_file_locks, "_REPLACE_RETRY_SECONDS", 0)
    bridge._atomic_write_user_json(
        target, {"projects": {"C:/w": {"hasTrustDialogAccepted": True}}}
    )
    assert json.loads(target.read_text(encoding="utf-8"))["projects"]["C:/w"]
    assert [path.name for path in tmp_path.iterdir()] == [".claude.json"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows refuses to replace an open file.")
def test_claude_json_write_waits_for_a_reader_to_close_the_file(tmp_path: Path) -> None:
    target = tmp_path / ".claude.json"
    target.write_text("{}", encoding="utf-8")
    handle = target.open("rb")
    release = threading.Timer(0.2, handle.close)
    release.start()
    try:
        bridge._atomic_write_user_json(target, {"hasCompletedOnboarding": True})
    finally:
        release.join()
        handle.close()
    assert json.loads(target.read_text(encoding="utf-8")) == {"hasCompletedOnboarding": True}


def test_bridge_state_read_retries_a_sharing_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state.json"
    state.write_text('{"seen": ["a"]}', encoding="utf-8")
    real_read_text = Path.read_text
    failures = iter([True, True])

    def flaky_read_text(self: Path, *args: object, **kwargs: object) -> str:
        if self == state and next(failures, False):
            raise PermissionError(13, "Permission denied")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(windows_file_locks, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_file_locks, "_REPLACE_RETRY_SECONDS", 0)
    monkeypatch.setattr(Path, "read_text", flaky_read_text)
    assert bridge._read_json_file(state) == {"seen": ["a"]}


def test_bridge_state_read_gives_up_after_the_retry_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def denied(self: Path, *args: object, **kwargs: object) -> str:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(windows_file_locks, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_file_locks, "_REPLACE_RETRY_SECONDS", 0)
    monkeypatch.setattr(Path, "read_text", denied)
    with pytest.raises(PermissionError):
        bridge._read_json_file(tmp_path / "state.json")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows refuses to replace an open file.")
def test_bridge_state_write_waits_for_a_reader_to_close_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", tmp_path)
    state = tmp_path / "state.json"
    state.write_text("{}", encoding="utf-8")
    handle = state.open("rb")
    release = threading.Timer(0.2, handle.close)
    release.start()
    try:
        bridge._write_json_file(state, {"seen": ["a"]})
    finally:
        release.join()
        handle.close()
    assert json.loads(state.read_text(encoding="utf-8")) == {"seen": ["a"]}
    assert [path.name for path in tmp_path.iterdir()] == ["state.json"]


def test_concurrent_trust_writes_keep_every_added_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / ".claude.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(windows_file_locks, "IS_WINDOWS", True)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT_PARENT", tmp_path / "bridge-root")
    env = {"HOME": str(tmp_path), "CLAUDE_CONFIG_DIR": str(config_dir)}
    added = [tmp_path / f"skills-{index}" for index in range(12)]
    for directory in added:
        directory.mkdir()
    start = threading.Barrier(len(added))

    def trust(directory: Path) -> None:
        start.wait()
        bridge.ensure_claude_workspace_trusted(tmp_path, env, added_dirs=(directory,))

    threads = [threading.Thread(target=trust, args=(directory,)) for directory in added]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    projects = json.loads((config_dir / ".claude.json").read_text(encoding="utf-8"))["projects"]
    missing = [d.name for d in added if d.resolve().as_posix() not in projects]
    assert missing == []


def test_claude_json_write_backs_off_for_seconds_before_giving_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Several Claude sessions starting at once can hold ``~/.claude.json`` for over a second."""
    sleeps: list[float] = []
    failures = iter([True] * 25)
    real_replace = windows_file_locks.os.replace

    def busy_replace(source: str, destination: Path) -> None:
        if next(failures, False):
            raise PermissionError(5, "Access is denied")
        real_replace(source, destination)

    monkeypatch.setattr(windows_file_locks.os, "replace", busy_replace)
    monkeypatch.setattr(windows_file_locks.time, "sleep", sleeps.append)
    target = tmp_path / ".claude.json"

    windows_file_locks.write_json_with_retry(target, {"ok": True})

    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}
    assert 4.0 < sum(sleeps) < 8.0
