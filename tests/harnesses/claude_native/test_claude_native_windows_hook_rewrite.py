"""Tests for the post-pass that rewrites finished POSIX hook settings for Windows."""

from __future__ import annotations

import base64
import copy
import logging
import shlex
from pathlib import Path
from typing import Any

import pytest

import omnigent.cli  # noqa: F401  (installs the fork patches)
from omnigent.harnesses.claude_native import bridge as claude_native_bridge
from omnigent.harnesses.claude_native.policy_hook_timeout import POLICY_HOOK_TIMEOUT_S
from omnigent.harnesses.claude_native.windows_hooks import (
    command_hook,
    windows_hook_settings,
)
from omnigent.native import shell as native_shell

_PYTHON = "C:/Program Files/Python/python.exe"


def _build(
    bridge_dir: Path, monkeypatch: pytest.MonkeyPatch, *, windows: bool, chain: str | None
) -> dict[str, Any]:
    monkeypatch.setattr(claude_native_bridge, "_BRIDGE_ROOT", bridge_dir.parent)
    monkeypatch.setattr(claude_native_bridge, "_TRUSTED_PARENT", bridge_dir.parent)
    monkeypatch.setattr(claude_native_bridge, "IS_WINDOWS", windows)
    monkeypatch.setattr(native_shell, "IS_WINDOWS", windows)
    monkeypatch.setattr(claude_native_bridge, "read_user_status_line_command", lambda: chain)
    return claude_native_bridge.build_hook_settings(
        bridge_dir,
        python_executable=_PYTHON,
        ap_server_url="http://127.0.0.1:1",
        subagent_router_dir=bridge_dir,
        turn_routing=True,
    )


@pytest.mark.parametrize("chain", [None, "bun run hud --flag 'a b' | cat"])
def test_post_pass_over_posix_settings_equals_windows_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chain: str | None
) -> None:
    """Rewriting POSIX settings yields what ``build_hook_settings`` emits on Windows."""
    bridge_dir = tmp_path / "bridge dir"
    posix = _build(bridge_dir, monkeypatch, windows=False, chain=chain)
    windows = _build(bridge_dir, monkeypatch, windows=True, chain=chain)

    assert windows_hook_settings(posix, python=_PYTHON, bridge_dir=bridge_dir) == windows


def test_post_pass_rewrites_known_hooks_to_literal_argv(tmp_path: Path) -> None:
    bridge_dir = tmp_path / "bridge"
    stderr = bridge_dir / "hook.stderr"
    quoted_bridge = shlex.quote(str(bridge_dir))
    quoted_stderr = shlex.quote(str(stderr))
    settings = {
        "hooks": {
            "Stop": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": (
                                "env TMPDIR=/tmp/x /usr/bin/python3 -I -m omnigent.some.hook "
                                f"--bridge-dir {quoted_bridge} 2>> {quoted_stderr}"
                            ),
                        }
                    ]
                }
            ],
            "PreToolUse": [
                {
                    "matcher": "Task",
                    "hooks": [
                        {
                            "type": "command",
                            "command": (
                                "/usr/bin/python3 -I -m omnigent.some.router --bridge-dir "
                                f"{quoted_bridge} --router-dir /r"
                            ),
                            "timeout": 7,
                        }
                    ],
                }
            ],
        }
    }

    result = windows_hook_settings(settings, python=_PYTHON, bridge_dir=bridge_dir)

    stop = result["hooks"]["Stop"][0]["hooks"][0]
    assert stop == command_hook(
        [_PYTHON, "-I", "-m", "omnigent.some.hook", "--bridge-dir", str(bridge_dir)],
        stderr_file=stderr,
    )
    router = result["hooks"]["PreToolUse"][0]
    assert router["matcher"] == "Task"
    assert router["hooks"][0] == {
        **command_hook(
            [
                _PYTHON,
                "-I",
                "-m",
                "omnigent.some.router",
                "--bridge-dir",
                str(bridge_dir),
                "--router-dir",
                "/r",
            ]
        ),
        "timeout": 7,
    }


def test_windows_evaluate_policy_hook_has_no_unexpanded_start_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    The argv hook runs without a shell, so the POSIX ``date +%s`` start time is dropped.

    A literal ``$hook_started`` would fail argument parsing, and a hook that fails
    to start does not block the tool. The Python hook measures its own start instead.
    """
    bridge_dir = tmp_path / "bridge"
    posix = _build(bridge_dir, monkeypatch, windows=False, chain=None)
    posix_command = posix["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "--hook-started-at" in posix_command
    assert "X-Omnigent-Policy-Started-At" in posix_command

    windows = windows_hook_settings(posix, python=_PYTHON, bridge_dir=bridge_dir)

    for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure", "UserPromptSubmit"):
        for group in windows["hooks"][event]:
            for hook in group["hooks"]:
                argv = " ".join([hook["command"], *hook.get("args", [])])
                if "evaluate-policy" not in argv:
                    continue
                assert "args" in hook, event
                assert "--hook-started-at" not in hook["args"], event
                assert "$" not in argv, event
                assert hook["args"][-5:] == [
                    "evaluate-policy",
                    "--bridge-dir",
                    str(bridge_dir),
                    "--hook-timeout-s",
                    str(int(POLICY_HOOK_TIMEOUT_S)),
                ]
                assert hook["timeout"] == POLICY_HOOK_TIMEOUT_S


def test_post_pass_does_not_mutate_input_and_is_idempotent(tmp_path: Path) -> None:
    bridge_dir = tmp_path / "bridge"
    shared = {
        "type": "command",
        "command": (
            "/usr/bin/python3 -I -m omnigent.some.hook "
            f"--bridge-dir {shlex.quote(str(bridge_dir))}"
        ),
    }
    settings = {"hooks": {"Stop": [{"hooks": [shared]}], "SessionEnd": [{"hooks": [shared]}]}}
    original = copy.deepcopy(settings)

    once = windows_hook_settings(settings, python=_PYTHON, bridge_dir=bridge_dir)
    twice = windows_hook_settings(once, python=_PYTHON, bridge_dir=bridge_dir)

    assert settings == original
    assert once["hooks"]["Stop"] == once["hooks"]["SessionEnd"]
    assert twice == once


def test_post_pass_rewrites_curl_relay_with_python_fallback(tmp_path: Path) -> None:
    bridge_dir = tmp_path / "bridge"
    command = (
        "p=$(cat); if [ -r /r.env ]; then . /r.env; "
        'out=$(printf \'%s\' "$p" | curl -sf --max-time 5 "$URL" 2>/dev/null) '
        "&& { printf '%s' \"$out\"; exit 0; }; fi; "
        f"printf '%s' \"$p\" | env TMPDIR=/t /usr/bin/python3 -I -m omnigent.some.hook "
        f"evaluate-policy --bridge-dir {shlex.quote(str(bridge_dir))}"
    )
    settings = {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": command}]}]}}

    result = windows_hook_settings(settings, python=_PYTHON, bridge_dir=bridge_dir)

    assert result["hooks"]["PreToolUse"][0]["hooks"][0] == command_hook(
        [
            _PYTHON,
            "-I",
            "-m",
            "omnigent.some.hook",
            "evaluate-policy",
            "--bridge-dir",
            str(bridge_dir),
        ]
    )


@pytest.mark.parametrize(
    "command",
    [
        'p=$(cat); printf \'%s\' "$p" | curl -sf "$URL" >/dev/null',
        "if [ ! -e /m ]; then cat >/dev/null; else "
        "/usr/bin/python3 -I -m omnigent.some.hook framework-context --bridge-dir /b; fi",
    ],
)
def test_post_pass_leaves_unknown_posix_shell_hooks_and_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, command: str
) -> None:
    settings = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]}}

    with caplog.at_level(logging.WARNING):
        result = windows_hook_settings(settings, python=_PYTHON, bridge_dir=tmp_path)

    assert result == settings
    assert "No Windows rewrite for POSIX-only Claude hook command" in caplog.text


def test_post_pass_rewrites_the_memory_permission_hook_to_argv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The curl-only grant hook under PreToolUse must not trip the fail-closed gate."""
    bridge_dir = tmp_path / "bridge dir"
    posix = _build(bridge_dir, monkeypatch, windows=False, chain=None)
    [posix_group] = [
        group for group in posix["hooks"]["PreToolUse"] if "memory_" in group.get("matcher", "")
    ]
    assert "/hook/claude/memory-permission" in posix_group["hooks"][0]["command"]

    result = windows_hook_settings(posix, python=_PYTHON, bridge_dir=bridge_dir)

    [group] = [
        group
        for group in result["hooks"]["PreToolUse"]
        if group.get("matcher") == posix_group["matcher"]
    ]
    assert group["matcher"] == posix_group["matcher"]
    assert group["hooks"] == [
        command_hook(
            [
                _PYTHON,
                "-I",
                "-m",
                "omnigent.harnesses.claude_native.memory_permission_hook",
                "--bridge-dir",
                str(bridge_dir),
            ]
        )
    ]


def test_post_pass_keeps_the_chained_status_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chain = "bun run hud --flag 'a b' | cat"
    bridge_dir = tmp_path / "bridge dir"
    posix = _build(bridge_dir, monkeypatch, windows=False, chain=chain)

    result = windows_hook_settings(posix, python=_PYTHON, bridge_dir=bridge_dir)

    tokens = shlex.split(result["statusLine"]["command"])
    encoded = tokens[tokens.index("--chain-b64") + 1]
    assert base64.b64decode(encoded).decode("utf-8") == chain


def test_post_pass_ignores_settings_without_hooks(tmp_path: Path) -> None:
    settings: dict[str, Any] = {"model": "x"}

    assert windows_hook_settings(settings, python=_PYTHON, bridge_dir=tmp_path) == settings


def _argv_hook_entries(settings: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        entry
        for groups in settings["hooks"].values()
        for group in groups
        for entry in group["hooks"]
    ]


def test_windows_build_has_no_posix_shell_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every Windows hook (relay, context, policy-guarded, turn-end) is a python -I -m argv."""
    bridge_dir = tmp_path / "bridge dir"
    settings = _build(bridge_dir, monkeypatch, windows=True, chain=None)

    entries = _argv_hook_entries(settings)
    assert entries
    for entry in entries:
        text = entry["command"] + " " + " ".join(entry.get("args", []))
        for marker in ("curl ", "sh -c", "[ ! -e", "/dev/null", "'", "$(cat"):
            assert marker not in text, text
        assert "args" in entry, entry
        assert entry["args"][:2] == ["-X", "utf8"], entry
        assert "-I" in entry["args"], entry
        assert "-m" in entry["args"], entry


def test_windows_build_keeps_context_and_policy_subcommands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge_dir = tmp_path / "bridge dir"
    settings = _build(bridge_dir, monkeypatch, windows=True, chain=None)

    subcommands = {
        arg
        for entry in _argv_hook_entries(settings)
        for arg in entry["args"]
        if arg in {"startup-context", "framework-context", "evaluate-policy", "route-turn"}
    }
    assert subcommands == {"startup-context", "framework-context", "evaluate-policy", "route-turn"}


def test_post_pass_strips_context_guard_and_keeps_timeout(tmp_path: Path) -> None:
    bridge_dir = tmp_path / "bridge"
    stderr = bridge_dir / "hook.stderr"
    context_file = shlex.quote(str(bridge_dir / "ctx.txt"))
    command = (
        f"if [ ! -e {context_file} ]; then cat >/dev/null; exit 0; fi; "
        "/usr/bin/python3 -I -m omnigent.some.hook framework-context "
        f"--bridge-dir {shlex.quote(str(bridge_dir))} 2>> {shlex.quote(str(stderr))}"
    )
    settings = {
        "hooks": {
            "SessionStart": [{"hooks": [{"type": "command", "command": command, "timeout": 9}]}]
        }
    }

    result = windows_hook_settings(settings, python=_PYTHON, bridge_dir=bridge_dir)

    assert result["hooks"]["SessionStart"][0]["hooks"][0] == {
        **command_hook(
            [
                _PYTHON,
                "-I",
                "-m",
                "omnigent.some.hook",
                "framework-context",
                "--bridge-dir",
                str(bridge_dir),
            ],
            stderr_file=stderr,
        ),
        "timeout": 9,
    }
