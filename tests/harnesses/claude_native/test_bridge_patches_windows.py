"""Behaviour of the fork wrappers applied to the Claude native bridge."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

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
