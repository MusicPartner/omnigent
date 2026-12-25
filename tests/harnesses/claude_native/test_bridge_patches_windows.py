"""Behaviour of the fork wrappers applied to the Claude native bridge."""

from __future__ import annotations

import contextlib
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from omnigent import windows_file_locks
from omnigent._fork import patches
from omnigent.harnesses.claude_native import bridge, windows_bridge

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


def test_trust_write_outlasts_a_lock_holder_that_is_still_retrying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from filelock import Timeout

    calls: list[Path] = []

    def busy_twice(workspace: Path) -> None:
        calls.append(workspace)
        if len(calls) < 3:
            raise Timeout("held")

    monkeypatch.setattr(windows_file_locks, "IS_WINDOWS", True)
    trust = windows_file_locks.wrap_ensure_claude_workspace_trusted(busy_twice)
    trust(tmp_path)
    assert calls == [tmp_path] * 3

    monkeypatch.setattr(windows_file_locks, "_TRUST_LOCK_TIMEOUT_SECONDS", 0.0)
    calls.clear()
    with pytest.raises(Timeout):
        trust(tmp_path)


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


_TRUST_PANE = "\n".join(
    [
        windows_bridge.WORKSPACE_TRUST_HINT,
        f"❯ {windows_bridge.WORKSPACE_TRUST_NO}",
        f"  {windows_bridge.WORKSPACE_TRUST_YES}",
    ]
)


def _first_ready_wait(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Mock, list[dict[str, Any]]]:
    """The first-readiness wrapper around a recording original, with a recording gate."""
    monkeypatch.setattr(bridge, "IS_WINDOWS", True)
    waits: list[dict[str, Any]] = []
    monkeypatch.setattr(
        bridge,
        "_wait_for_claude_prompt_ready",
        lambda *_args, **kwargs: waits.append(
            {**kwargs, "answering": windows_bridge._TRUST_ANSWERING.get()}
        ),
    )
    original = Mock()
    return windows_bridge.wrap_reclaim_and_wait_for_prompt(original, bridge), original, waits


def test_first_ready_wait_returns_before_the_original_when_the_marker_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrapper, original, waits = _first_ready_wait(monkeypatch)

    with windows_bridge.workspace_trust_allowed():
        wrapper(tmp_path, "/tmp/sock", "main", timeout_s=30.0, ready_timeout_s=None)

    original.assert_not_called()
    assert waits == [{"timeout_s": 30.0, "bridge_dir": tmp_path, "answering": tmp_path}]
    assert (tmp_path / windows_bridge.PROMPT_READY_FILE).exists()
    assert windows_bridge._TRUST_ANSWERING.get() is None


def test_first_ready_wait_keeps_a_hard_cap_without_slow_boot_extension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrapper, original, waits = _first_ready_wait(monkeypatch)

    with windows_bridge.workspace_trust_allowed():
        wrapper(tmp_path, "/tmp/sock", "main", timeout_s=30.0, ready_timeout_s=9.0)

    original.assert_not_called()
    assert waits == [
        {
            "timeout_s": 9.0,
            "bridge_dir": tmp_path,
            "extend_for_slow_boot": False,
            "answering": tmp_path,
        }
    ]


@pytest.mark.parametrize("marker", [True, False], ids=["marker-present", "trust-not-allowed"])
def test_first_ready_wait_runs_the_upstream_reclaim_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marker: bool
) -> None:
    wrapper, original, waits = _first_ready_wait(monkeypatch)
    if marker:
        (tmp_path / windows_bridge.PROMPT_READY_FILE).touch()

    with windows_bridge.workspace_trust_allowed() if marker else contextlib.nullcontext():
        wrapper(tmp_path, "/tmp/sock", "main", timeout_s=30.0, ready_timeout_s=None)

    original.assert_called_once_with(
        tmp_path, "/tmp/sock", "main", timeout_s=30.0, ready_timeout_s=None
    )
    assert waits == []


def test_off_windows_a_first_delivery_runs_the_upstream_reclaim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrapper, original, waits = _first_ready_wait(monkeypatch)
    monkeypatch.setattr(bridge, "IS_WINDOWS", False)
    reclaims = Mock()
    monkeypatch.setattr(bridge, "_reclaim_and_wait_for_prompt", reclaims)

    with windows_bridge.workspace_trust_allowed():
        wrapper(tmp_path, "/tmp/sock", "main", timeout_s=30.0, ready_timeout_s=None)
    windows_bridge.prepare_prompt_for_injection(tmp_path, "/tmp/sock", "main", timeout_s=30.0)

    original.assert_called_once_with(
        tmp_path, "/tmp/sock", "main", timeout_s=30.0, ready_timeout_s=None
    )
    reclaims.assert_not_called()
    assert waits == []
    assert not (tmp_path / windows_bridge.PROMPT_READY_FILE).exists()


def test_first_ready_wait_records_no_marker_when_the_prompt_never_renders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrapper, _original, _waits = _first_ready_wait(monkeypatch)
    timeout = bridge.ClaudePromptTimeout("not ready")
    monkeypatch.setattr(bridge, "_wait_for_claude_prompt_ready", Mock(side_effect=timeout))

    with windows_bridge.workspace_trust_allowed(), pytest.raises(bridge.ClaudePromptTimeout):
        wrapper(tmp_path, "/tmp/sock", "main", timeout_s=0.0, ready_timeout_s=None)

    assert not (tmp_path / windows_bridge.PROMPT_READY_FILE).exists()
    assert windows_bridge._TRUST_ANSWERING.get() is None


def _capture(monkeypatch: pytest.MonkeyPatch, pane: str) -> tuple[Any, list[tuple[str, ...]]]:
    """The trust-answering capture around a fixed pane, recording the keys sent."""
    sent: list[tuple[str, ...]] = []
    monkeypatch.setattr(bridge, "_run_tmux", lambda *args: sent.append(args))
    monkeypatch.setattr(bridge, "_has_approval_wait", lambda _dir: False)
    return windows_bridge.wrap_capture_pane(lambda *_args, **_kwargs: pane, bridge), sent


def test_capture_answers_the_trust_dialog_during_a_first_readiness_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture, sent = _capture(monkeypatch, _TRUST_PANE)
    token = windows_bridge._TRUST_ANSWERING.set(tmp_path)
    try:
        assert capture("/tmp/sock", "main") == ""
    finally:
        windows_bridge._TRUST_ANSWERING.reset(token)

    assert [keys[-1] for keys in sent] == ["Down", "Enter"]


def test_capture_leaves_the_trust_dialog_alone_outside_a_first_readiness_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture, sent = _capture(monkeypatch, _TRUST_PANE)

    assert capture("/tmp/sock", "main") == _TRUST_PANE
    assert sent == []


def test_capture_sends_nothing_while_an_approval_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture, sent = _capture(monkeypatch, _TRUST_PANE)
    monkeypatch.setattr(bridge, "_has_approval_wait", lambda _dir: True)
    token = windows_bridge._TRUST_ANSWERING.set(tmp_path)
    try:
        assert capture("/tmp/sock", "main") == _TRUST_PANE
    finally:
        windows_bridge._TRUST_ANSWERING.reset(token)

    assert sent == []


def test_slash_commands_may_answer_the_trust_dialog(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bridge, "IS_WINDOWS", True)
    seen: list[bool] = []
    wrapped = windows_bridge.wrap_allow_workspace_trust(
        lambda: seen.append(windows_bridge._TRUST_ALLOWED.get())
    )

    wrapped()

    assert seen == [True]
    assert windows_bridge._TRUST_ALLOWED.get() is False
    assert hasattr(bridge.inject_slash_command, patches._ORIGINAL_ATTR)


def test_prompt_preparation_is_skipped_once_the_prompt_was_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / windows_bridge.PROMPT_READY_FILE).touch()
    reclaim = Mock()
    monkeypatch.setattr(bridge, "_reclaim_and_wait_for_prompt", reclaim)

    windows_bridge.prepare_prompt_for_injection(tmp_path, "/tmp/sock", "main", timeout_s=30.0)

    reclaim.assert_not_called()


def test_bridge_http_servers_use_the_exclusive_bind_server() -> None:
    assert bridge.ThreadingHTTPServer is windows_bridge.BridgeHTTPServer


@pytest.mark.skipif(sys.platform != "win32", reason="Claude Code's path forms on Windows")
def test_edit_guard_names_a_relocated_config_folder_as_claude_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    drive, rest = tmp_path.as_posix().split(":/", 1)

    rules = bridge._claude_config_edit_rules()

    assert f"Edit(//{drive.lower()}/{rest}/.claude.json)" in rules
    assert not [rule for rule in rules if ":/" in rule]


@pytest.mark.skipif(sys.platform != "win32", reason="Claude Code's path forms on Windows")
def test_mcp_choices_are_read_under_the_project_name_claude_writes(tmp_path: Path) -> None:
    from omnigent.harnesses.claude_native import mcp_controls

    (tmp_path / "repo" / ".git").mkdir(parents=True)

    key = mcp_controls.claude_project_config_key(tmp_path / "repo")

    assert key == (tmp_path / "repo").resolve().as_posix()
