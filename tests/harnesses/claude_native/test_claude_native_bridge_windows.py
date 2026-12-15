"""Windows variants of tests in the upstream ``test_claude_native_bridge`` module."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent.harnesses.claude_native import bridge as claude_native_bridge
from omnigent.harnesses.claude_native.bridge import (
    augment_claude_args,
    claude_global_config_path,
    display_cost_approval_popup,
    ensure_claude_workspace_trusted,
    inject_user_message,
    read_hook_events_from_offset,
    read_message_deltas_from_offset,
    read_transcript_items_from_offset,
    write_tmux_target,
)
from omnigent.native import native_cost_popup
from tests.harnesses.claude_native.test_claude_native_bridge import (  # noqa: F401
    _CLEAR_ONE_ROW_COMPOSER,
    _DETAILED_TRANSCRIPT_PANE,
    _INLINE_REVERSE_SEARCH_PANE,
    _LEAVE_COPY_MODE,
    _MODEL_PICKER_PANE,
    _REVERSE_SEARCH_PANE,
    _REWIND_PANE,
    _SETTINGS_PANEL_PANE,
    _SHELL_MODE_PANE,
    _TASK_DETAILS_PANE,
    _WRAPPED_BTW_PANE,
    _WRAPPED_DETAILED_TRANSCRIPT_PANE,
    _composer_pane,
    _fail_if_path_reads_before_offset,
    _load_invocation_settings,
    _trust_tmp_bridge_parent,
    _VirtualClock,
)

_TEST_TMUX_SOCKET_PATH = (
    Path("C:/tmp/example/tmux.sock") if os.name == "nt" else Path("/tmp/example/tmux.sock")
)


def test_read_transcript_items_from_offset_skips_existing_prefix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Byte-offset transcript reads do not reparse old JSONL prefixes.

    A poll after a large existing transcript should seek directly to
    the saved byte offset. The patched file wrapper raises if reads
    touch the old prefix, so this test fails under the prior full-file
    rescan behavior.
    """
    transcript_path = tmp_path / "session.jsonl"
    prefix = "".join(
        json.dumps(
            {
                "type": "user",
                "uuid": f"prefix-{index}",
                "message": {"role": "user", "content": f"prefix {index}"},
            }
        )
        + "\n"
        for index in range(100)
    )
    with transcript_path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(
            prefix
            + json.dumps(
                {
                    "type": "assistant",
                    "uuid": "assistant-new",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "new output"}],
                    },
                }
            )
            + "\n"
        )
    prefix_offset = len(prefix.encode("utf-8"))
    _fail_if_path_reads_before_offset(monkeypatch, transcript_path, prefix_offset)

    result = read_transcript_items_from_offset(
        transcript_path,
        prefix_offset,
        start_line=100,
        agent_name="claude-native-ui",
    )

    assert result.line_cursor == 101
    assert result.byte_offset == transcript_path.stat().st_size
    assert [item.item_type for item in result.items] == ["message"]
    assert result.items[0].data == {
        "role": "assistant",
        "agent": "claude-native-ui",
        "content": [{"type": "output_text", "text": "new output"}],
    }


def test_read_transcript_line_cursor_migration_preserves_legacy_source_ids(
    tmp_path: Path,
) -> None:
    """
    Line-cursor migration keeps UUID-less fallback ids stable.

    Older forwarder state can contain ``line-N`` source ids in
    ``seen_source_ids``. The compatibility reader must keep producing
    that legacy id shape for the migration poll so already-posted
    UUID-less items are not duplicated before future byte-offset polls
    switch to byte-based fallbacks.
    """
    transcript_path = tmp_path / "session.jsonl"
    first_record = (
        json.dumps(
            {
                "type": "user",
                "message": {"role": "user", "content": "already forwarded"},
            }
        )
        + "\n"
    )
    with transcript_path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(
            first_record
            + json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "new output"}],
                    },
                }
            )
            + "\n"
        )

    migrated = claude_native_bridge.read_transcript_items_since_with_position(
        transcript_path,
        1,
        agent_name="claude-native-ui",
    )
    byte_offset = len(first_record.encode("utf-8"))
    byte_reader = read_transcript_items_from_offset(
        transcript_path,
        byte_offset,
        start_line=1,
        agent_name="claude-native-ui",
    )

    assert [item.source_id for item in migrated.items] == ["line-2:0:message"]
    assert [item.source_id for item in byte_reader.items] == [f"byte-{byte_offset}:0:message"]


def test_read_hook_events_from_offset_skips_existing_prefix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Byte-offset hook reads parse only hook records appended after the cursor.

    This guards the status forwarder hot path: many old hook records
    must not be rescanned on every poll once a byte cursor exists.
    """
    bridge_dir = tmp_path / "bridge"
    bridge_dir.mkdir()
    hooks_path = bridge_dir / "hooks.jsonl"
    prefix = "".join(
        json.dumps({"payload": {"hook_event_name": "SessionStart"}}) + "\n" for _index in range(50)
    )
    with hooks_path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(prefix + json.dumps({"payload": {"hook_event_name": "Stop"}}) + "\n")
    prefix_offset = len(prefix.encode("utf-8"))
    _fail_if_path_reads_before_offset(monkeypatch, hooks_path, prefix_offset)

    result = read_hook_events_from_offset(
        bridge_dir,
        prefix_offset,
        start_event_count=50,
    )

    assert result.event_cursor == 51
    assert result.byte_offset == hooks_path.stat().st_size
    assert [record.event_name for record in result.records] == ["Stop"]


def test_generated_claude_subprocesses_pin_runner_tmpdir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MCP and Python hooks use the temp root that created the bridge."""
    monkeypatch.setattr(claude_native_bridge, "IS_WINDOWS", False)
    monkeypatch.setattr("omnigent.native.shell.IS_WINDOWS", False)
    monkeypatch.setattr(native_cost_popup, "IS_WINDOWS", False)
    runner_tmpdir = tmp_path / "runner-tmp"
    bridge_dir = (
        runner_tmpdir
        / f"omnigent-{claude_native_bridge.stable_user_id()}"
        / "claude-native"
        / "session"
    )
    bridge_dir.mkdir(parents=True)
    inherited_tmpdir = tmp_path / "shell-tmp"
    inherited_tmpdir.mkdir()
    monkeypatch.setattr(
        "omnigent.harnesses.claude_native.bridge._TRUSTED_PARENT",
        runner_tmpdir,
    )
    monkeypatch.setenv("TMPDIR", str(inherited_tmpdir))

    args = augment_claude_args(
        (),
        bridge_dir=bridge_dir,
        python_executable="/venv/bin/python",
        ap_server_url="http://127.0.0.1:8787",
        subagent_router_dir=bridge_dir,
        turn_routing=True,
    )
    mcp_config = json.loads(args[args.index("--mcp-config") + 1])
    settings = _load_invocation_settings(args)

    server_env = mcp_config["mcpServers"]["omnigent"]["env"]
    assert server_env["TMPDIR"] == str(runner_tmpdir)
    python_commands = [
        hook["command"]
        for entries in settings["hooks"].values()
        for entry in entries
        for hook in entry["hooks"]
        if "/venv/bin/python" in hook["command"]
    ]
    assert len(python_commands) == 21
    expected_tmpdir = f"env TMPDIR={shlex.quote(str(runner_tmpdir))}"
    assert all(expected_tmpdir in command for command in python_commands)


@pytest.mark.parametrize(
    "api_key_helper",
    (
        "printf %s sk-sentinel-do-not-use",
        "credential-helper --token sk-sentinel-do-not-use",
    ),
)
def test_augment_claude_args_materializes_api_key_helper(
    tmp_path: Path,
    api_key_helper: str,
) -> None:
    bridge_dir = tmp_path / "session"

    args = augment_claude_args(
        (),
        bridge_dir=bridge_dir,
        api_key_helper=api_key_helper,
    )

    settings_path = Path(args[args.index("--settings") + 1])
    settings = _load_invocation_settings(args)
    assert all("sk-sentinel-do-not-use" not in arg for arg in args)
    assert settings["apiKeyHelper"] == api_key_helper
    assert settings_path.parent == bridge_dir
    if os.name != "nt":
        assert bridge_dir.stat().st_mode & 0o777 == 0o700
        assert settings_path.stat().st_mode & 0o777 == 0o600


def test_augment_claude_args_keeps_permission_hook_without_launch_session_id(
    tmp_path: Path,
) -> None:
    """
    Permission routing no longer depends on a launch-time conversation id.

    The command hook reads the active session from bridge config at
    hook time, so launch-time conversation ids are not part of the
    hook settings contract.
    """
    args = augment_claude_args(
        (),
        bridge_dir=tmp_path,
        ap_server_url="http://127.0.0.1:8787",
    )
    settings = _load_invocation_settings(args)
    assert settings["hooks"]["PermissionRequest"][0]["hooks"][0]["type"] == "command"
    session_start_command = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert "--conversation-url" not in session_start_command
    assert "companyAnnouncements" not in settings
    status_command = settings["statusLine"]["command"]
    assert (
        "context_raw.json" in status_command
        if os.name != "nt"
        else "omnigent.harnesses.claude_native.status" in status_command
    )


def test_write_tmux_target_persists_socket_and_target(tmp_path: Path) -> None:
    """
    The runner advertisement file is shaped so the harness can find it.

    This catches mismatches between runner-side writes and the
    harness-side ``inject_user_message`` reader, which would cause
    the web UI to time out with "tmux target not advertised yet".
    """
    bridge_dir = tmp_path / "bridge"
    before = time.time()
    socket_path = _TEST_TMUX_SOCKET_PATH

    write_tmux_target(
        bridge_dir,
        socket_path=socket_path,
        tmux_target="claude:0.0",
        pid=12345,
    )
    after = time.time()

    payload = json.loads((bridge_dir / "tmux.json").read_text(encoding="utf-8"))
    assert payload["socket_path"] == str(socket_path)
    assert payload["tmux_target"] == "claude:0.0"
    assert payload["pid"] == 12345
    assert before <= payload["updated_at"] <= after


@pytest.mark.parametrize(
    "content,expected_payload",
    [
        # Plain single line: content bytes only; the submit Enter is a separate call.
        ("hello world", b"hello world"),
        # Multi-line: interior newline rides as CR inside the paste so
        # Claude's TUI keeps it as data instead of submitting per line.
        ("line one\nline two", b"line one\rline two"),
        # Exactly two line breaks stay two: a third CR tips Claude Code into
        # collapsing the paste to a "[Pasted text #N +3 lines]" placeholder.
        ("first line\n\nthird line", b"first line\r\rthird line"),
        # A trailing newline is dropped: it adds nothing before the submit Enter
        # and would be the third break that collapses the paste.
        ("first line\n\nthird line\n", b"first line\r\rthird line"),
        # Trailing "\" escapes an appended paste CR, not the submit Enter.
        ("deploy to prod\\", b"deploy to prod\\\r"),
        # A "\" the user already followed with a newline needs no extra CR.
        ("deploy to prod\\\n", b"deploy to prod\\\r"),
        # The guard looks at the encoded bytes: a dropped control byte after
        # the "\" still leaves it trailing.
        ("deploy to prod\\\x07", b"deploy to prod\\\r"),
        # CRLF line endings coalesce to a single CR (no doubled blank line).
        ("a\r\nb", b"a\rb"),
        # A stray ESC in the content is dropped so it can't prematurely
        # close the bracketed-paste sequence on Claude's side.
        ("a\x1bb", b"ab"),
        # Large payload (a PR diff in a sub-agent dispatch). Must ride the
        # load-buffer file — per-byte send-keys argv tripped tmux's ~16KB
        # client→server command cap with "command too long".
        ("x" * 100_000, b"x" * 100_000),
    ],
    ids=[
        "plain",
        "multiline",
        "two-line-breaks",
        "trailing-newline",
        "trailing-backslash",
        "backslash-then-newline",
        "backslash-then-dropped-control",
        "crlf",
        "embedded-esc",
        "large",
    ],
)
@pytest.mark.parametrize("windows", [False, True], ids=["tmux", "psmux"])
def test_inject_user_message_pastes_content_then_submits(
    content: str,
    expected_payload: bytes,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    windows: bool,
) -> None:
    """
    Every message is delivered as one bracketed paste, then a separate Enter.

    The paste goes via ``load-buffer`` (from a temp file, so size is
    unbounded — tmux caps a single command at ~16KB, which a PR-diff
    dispatch exceeded as "command too long") then ``paste-buffer -p``,
    with interior newlines encoded as CR so Claude Code's TUI keeps
    multi-line input as a single editable block instead of submitting on
    each newline (anthropics/claude-code#52126). Fails if the harness
    regresses to send-keys argv delivery, drops the trailing Enter, or
    stops clearing the stale buffer.
    """
    monkeypatch.setattr(claude_native_bridge, "IS_WINDOWS", windows)
    # The argv below names the bare program; resolving the installed psmux is tested elsewhere.
    monkeypatch.setattr("omnigent.native.mux.psmux_on_path", lambda: None)
    monkeypatch.setattr("omnigent.harnesses.claude_native.bridge._TRUSTED_PARENT", tmp_path)
    bridge_dir = tmp_path / "bridge"
    socket_path = _TEST_TMUX_SOCKET_PATH
    write_tmux_target(
        bridge_dir,
        socket_path=socket_path,
        tmux_target="claude:0.0",
    )
    (bridge_dir / claude_native_bridge._PROMPT_READY_FILE).touch()

    captured: list[list[str]] = []
    loaded_payloads: list[bytes] = []
    # Simulates Claude Code's input-box state machine: empty before the
    # paste, draft (collapsed-paste placeholder) after the paste, empty
    # again once Enter submits. The paste-committed and submit-verified
    # gates both poll capture-pane, so a static pane would either stall
    # the paste gate (draft never appears) or fail verification.
    tui = {"pane": _composer_pane()}

    def _fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        """
        Record tmux calls; simulate the TUI's input-box state.

        ``capture-pane`` calls (the readiness / paste-committed /
        submit-verified polls) return the current simulated pane and
        are not recorded — the assertions below count only the
        delivery invocations. ``load-buffer`` calls read the temp
        file's bytes at call time (the harness unlinks it after the
        paste, so asserting later would race the cleanup).
        ``paste-buffer`` puts the draft into the simulated input box;
        ``Enter`` clears it (submit).

        :param cmd: Argv list passed to subprocess.run.
        :param kwargs: Subprocess kwargs (capture_output, text, etc.).
        :returns: A fake CompletedProcess with rc=0.
        """
        del kwargs
        if "capture-pane" in cmd:
            return SimpleNamespace(returncode=0, stdout=tui["pane"], stderr="")
        if "load-buffer" in cmd:
            loaded_payloads.append(Path(cmd[-1]).read_bytes())
        if "paste-buffer" in cmd:
            tui["pane"] = _composer_pane("[Pasted text #1 +2 lines]")
        if cmd[-1] == "Enter":
            tui["pane"] = _composer_pane()
        captured.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", _fake_run)
    inject_user_message(bridge_dir, content=content)

    # Refocus, clear the composer, paste, and submit in order.
    assert len(captured) == 5, f"Expected 5 tmux calls, got {len(captured)}."
    refocus, clear, load, paste, submit = captured
    assert refocus[-4:] == ["send-keys", "-t", "claude:0.0", "Space"]
    assert clear[3:8] == _LEAVE_COPY_MODE
    assert clear[-4:] == ["-l", "-t", "claude:0.0", _CLEAR_ONE_ROW_COMPOSER]
    # An extra CR collapses a two-break message into a placeholder; a newline
    # left as \n (not CR) is the anthropics/claude-code#52126 collapse.
    assert loaded_payloads == [expected_payload]
    assert load[:6] == [
        "psmux" if claude_native_bridge.IS_WINDOWS else "tmux",
        "-S",
        str(socket_path),
        "load-buffer",
        "-b",
        "omnigent-paste",
    ]
    assert load[6:-1] == (["-t", "claude:0.0"] if windows else [])
    assert Path(load[-1]).parent == bridge_dir
    assert not Path(load[-1]).exists()
    # -p (bracketed-paste markers) dropped = newlines submit per-line in
    # the TUI; -d dropped = stale buffer copies accumulate server-side.
    assert paste == [
        "psmux" if claude_native_bridge.IS_WINDOWS else "tmux",
        "-S",
        str(socket_path),
        "paste-buffer",
        "-p",
        "-d",
        "-b",
        "omnigent-paste",
        "-t",
        "claude:0.0",
    ]
    assert submit == [
        "psmux" if claude_native_bridge.IS_WINDOWS else "tmux",
        "-S",
        str(socket_path),
        *_LEAVE_COPY_MODE,
        "send-keys",
        "-t",
        "claude:0.0",
        "Enter",
    ]
    assert not list(bridge_dir.glob("paste_*.bin"))


@pytest.mark.parametrize("windows", [False, True], ids=["tmux", "psmux"])
@pytest.mark.parametrize("failed_command", ["load-buffer", "paste-buffer"])
def test_inject_user_message_buffer_failure_cleans_file_without_submitting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    windows: bool,
    failed_command: str,
) -> None:
    """A failed buffer operation cannot submit a partial or stale draft."""
    monkeypatch.setattr(claude_native_bridge, "IS_WINDOWS", windows)
    monkeypatch.setattr(claude_native_bridge, "_TRUSTED_PARENT", tmp_path)
    bridge_dir = tmp_path / "bridge"
    write_tmux_target(bridge_dir, socket_path=_TEST_TMUX_SOCKET_PATH, tmux_target="claude:0.0")
    (bridge_dir / claude_native_bridge._PROMPT_READY_FILE).touch()
    commands: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        del kwargs
        if "capture-pane" in cmd:
            return SimpleNamespace(returncode=0, stdout=_composer_pane(), stderr="")
        commands.append(cmd)
        if cmd[3] == "load-buffer":
            # v0.23 payload encoding: no trailing CR for content without a trailing backslash.
            assert Path(cmd[-1]).read_bytes() == b"hello"
        failed = cmd[3] == failed_command
        return SimpleNamespace(returncode=int(failed), stdout="", stderr="buffer failed")

    monkeypatch.setattr("subprocess.run", fake_run)
    with pytest.raises(RuntimeError, match="buffer failed"):
        inject_user_message(bridge_dir, content="hello")

    assert not any(cmd[-1] == "Enter" for cmd in commands)
    assert list(bridge_dir.glob("paste_*.bin")) == []
    if failed_command == "load-buffer":
        assert not any(cmd[3] == "paste-buffer" for cmd in commands)


def _redirect_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> Path:
    """
    Point ``Path.home()`` (and thus ``~/.claude.json``) at a temp dir.

    ``Path.home()`` resolves ``~`` via ``$HOME`` on POSIX and
    ``%USERPROFILE%`` on Windows, so set both names before checking the
    resolved path.

    :param monkeypatch: Pytest monkeypatch fixture.
    :param home: Temp directory to use as the fake home, e.g.
        ``tmp_path / "home"``.
    :returns: The ``.claude.json`` path inside *home*.
    """
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    # Inherited selectors would move Claude's global config elsewhere.
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_CUSTOM_OAUTH_URL", raising=False)
    assert Path.home() == home  # guards against env-resolution surprises
    return home / ".claude.json"


def _symlink_or_skip(link: Path, target: Path, *, target_is_directory: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        pytest.skip(f"symlink creation is unavailable: {exc}")


def test_ensure_trusted_creates_config_when_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    A fresh host (no ``~/.claude.json``) gets both first-run gates set.

    This is the core workspace-trust case: an ``omnigent host`` machine that
    has never run Claude interactively. The global onboarding gate and the
    workspace and added-directory trust gates must be pre-accepted so Claude
    does not block on its TUI prompts.
    """
    config_path = _redirect_home(monkeypatch, tmp_path / "home")
    monkeypatch.setattr(
        "omnigent.harnesses.claude_native.bridge._BRIDGE_ROOT", tmp_path / "bridge"
    )
    workspace = tmp_path / "worktrees" / "feature-x"
    workspace.mkdir(parents=True)
    added_dir = tmp_path / "bridge" / "session-a" / "agent-skills"
    added_dir.mkdir(parents=True)
    (tmp_path / "bridge-link").symlink_to(tmp_path / "bridge", target_is_directory=True)

    ensure_claude_workspace_trusted(
        workspace, added_dirs=(tmp_path / "bridge-link" / "session-a" / "agent-skills",)
    )

    data = json.loads(config_path.read_text())
    # Global onboarding gate — without this Claude shows the theme/login
    # flow on a never-onboarded machine.
    assert data["hasCompletedOnboarding"] is True
    # Declined auto-mode default question — without this Claude asks "Make
    # auto mode your default permission mode?" when settings pin another mode.
    assert data["hasSeenAutoDefaultNudge"] is True
    # Declined "Try the new fullscreen renderer?" question (Claude Code 2.1.347+).
    assert data["fullscreenUpsellSeenCount"] == 3
    # Per-directory trust gate, keyed by the RESOLVED absolute path —
    # without this Claude shows "Do you trust the files in this folder?".
    assert data["projects"][workspace.resolve().as_posix()]["hasTrustDialogAccepted"] is True
    # Without this Claude 2.1.326+ asks "Adding a new directory", and Escape exits.
    # The overlay is trusted through the resolved bridge root.
    bridge_root = (tmp_path / "bridge").resolve()
    assert data["projects"][bridge_root.as_posix()]["hasTrustDialogAccepted"] is True
    assert added_dir.resolve().as_posix() not in data["projects"]
    assert (tmp_path / "bridge-link").as_posix() not in data["projects"]


def test_ensure_trusted_declines_auto_default_question_for_onboarded_user(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    An onboarded, trusted config gains only the declined startup answers.

    Claude Code asks "Make auto mode your default permission mode?" at
    startup until this key is set, and its pre-selected "Yes" rewrites the
    user's default mode. Declining it writes only ``hasSeenAutoDefaultNudge``,
    so seeding must leave every other key, including the user's mode, alone.
    """
    config_path = _redirect_home(monkeypatch, tmp_path / "home")
    workspace = tmp_path / "repo"
    workspace.mkdir()
    existing = {
        "oauthAccount": {"emailAddress": "user@example.com"},
        "hasCompletedOnboarding": True,
        "fullscreenUpsellSeenCount": 1,
        "projects": {workspace.resolve().as_posix(): {"hasTrustDialogAccepted": True}},
    }
    config_path.write_text(json.dumps(existing))

    ensure_claude_workspace_trusted(workspace)

    assert json.loads(config_path.read_text()) == {
        **existing,
        "hasSeenAutoDefaultNudge": True,
        "fullscreenUpsellSeenCount": 3,
    }


def test_ensure_trusted_preserves_existing_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Seeding adds only the gates; all other config is preserved.

    The file holds the user's OAuth account, MCP config, and per-project
    history. Clobbering any of it would be a regression, so this asserts
    an unrelated top-level key and a sibling project entry survive
    untouched while the new workspace's trust gate is added.
    """
    config_path = _redirect_home(monkeypatch, tmp_path / "home")
    other_workspace = tmp_path / "repo"
    other_workspace.mkdir()
    existing = {
        "oauthAccount": {"emailAddress": "user@example.com"},
        "hasCompletedOnboarding": True,
        "projects": {
            other_workspace.resolve().as_posix(): {
                "hasTrustDialogAccepted": True,
                "lastSessionId": "sess_existing",
            },
        },
    }
    config_path.write_text(json.dumps(existing))

    workspace = tmp_path / "worktrees" / "feature-y"
    workspace.mkdir(parents=True)
    ensure_claude_workspace_trusted(workspace)

    data = json.loads(config_path.read_text())
    # Unrelated top-level state survives — proves we merge, not overwrite.
    assert data["oauthAccount"] == {"emailAddress": "user@example.com"}
    # The pre-existing sibling project is untouched, including its own
    # non-trust keys (a naive ``projects = {key: {...}}`` would drop it).
    assert data["projects"][other_workspace.resolve().as_posix()] == {
        "hasTrustDialogAccepted": True,
        "lastSessionId": "sess_existing",
    }
    # The new workspace's trust gate was added alongside it.
    assert data["projects"][workspace.resolve().as_posix()]["hasTrustDialogAccepted"] is True


def test_ensure_trusted_idempotent_does_not_rewrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    When every gate is already set, the file is left byte-for-byte alone.

    The seed file is written in compact form; the helper's writer uses
    two-space indentation. So if the ``if not changed: return`` short-
    circuit were removed, the file would be reformatted and the bytes
    would differ — this test would then fail, proving it guards the
    no-op path (not merely that the values end up correct).
    """
    config_path = _redirect_home(monkeypatch, tmp_path / "home")
    bridge_root = tmp_path / "bridge"
    monkeypatch.setattr("omnigent.harnesses.claude_native.bridge._BRIDGE_ROOT", bridge_root)
    workspace = tmp_path / "worktrees" / "feature-z"
    workspace.mkdir(parents=True)
    added_dir = bridge_root / "session-a" / "agent-skills"
    added_dir.mkdir(parents=True)
    already = {
        "hasCompletedOnboarding": True,
        "hasSeenAutoDefaultNudge": True,
        "fullscreenUpsellSeenCount": 3,
        "projects": {
            workspace.resolve().as_posix(): {"hasTrustDialogAccepted": True},
            bridge_root.resolve().as_posix(): {"hasTrustDialogAccepted": True},
        },
    }
    # Compact, no indentation — distinct from the helper's indent=2 output.
    config_path.write_text(json.dumps(already, separators=(",", ":")))
    before = config_path.read_bytes()

    ensure_claude_workspace_trusted(workspace, added_dirs=(added_dir,))

    # Byte-identical → the helper detected no change and never wrote.
    assert config_path.read_bytes() == before


def test_ensure_trusted_seeds_legacy_config_when_present(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    A host with a legacy ``~/.claude/.config.json`` gets the gates seeded there.

    Claude Code loads that legacy file instead of ``~/.claude.json`` whenever
    it exists, so a seed in ``~/.claude.json`` is ignored and the trust
    dialog blocks every session rooted at the home directory.
    """
    home = tmp_path / "home"
    home_config_path = _redirect_home(monkeypatch, home)
    legacy_path = home / ".claude" / ".config.json"
    legacy_path.parent.mkdir()
    legacy_path.write_text(json.dumps({"oauthAccount": {"emailAddress": "user@example.com"}}))

    ensure_claude_workspace_trusted(home)

    data = json.loads(legacy_path.read_text())
    assert data["oauthAccount"] == {"emailAddress": "user@example.com"}
    assert data["hasCompletedOnboarding"] is True
    assert data["projects"][home.resolve().as_posix()]["hasTrustDialogAccepted"] is True
    # Writing the file Claude ignores would leave the prompt in place.
    assert not home_config_path.exists()


def test_claude_global_config_path_removes_dot_dot_like_path_join(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    ``..`` segments are removed lexically, as Claude's ``path.join`` does.

    A missing intermediate directory or a symlink before ``..`` must not change
    the selected file, and the legacy lookup follows the same rule. Seeding
    writes the launch env's file and leaves the runner's ``~/.claude.json``.
    """
    runner_config = _redirect_home(monkeypatch, tmp_path / "home")
    workspace = tmp_path / "workspace"
    (workspace / "selected").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere" / "deep"
    elsewhere.mkdir(parents=True)
    _symlink_or_skip(workspace / "link", elsewhere, target_is_directory=True)
    home = {"HOME": str(tmp_path / "home")}

    for config_dir in ("x/../selected", "link/../selected", str(workspace / "x/../selected")):
        env = {**home, "CLAUDE_CONFIG_DIR": config_dir}
        assert claude_global_config_path(workspace, env) == workspace / "selected" / ".claude.json"
    # Seeding through the selector updates the existing file without creating ``x``.
    env = {**home, "CLAUDE_CONFIG_DIR": "x/../selected"}
    ensure_claude_workspace_trusted(workspace, env=env)
    data = json.loads((workspace / "selected" / ".claude.json").read_text())
    assert data["projects"][workspace.resolve().as_posix()]["hasTrustDialogAccepted"] is True
    assert not (workspace / "x").exists()
    assert not runner_config.exists()
    (workspace / "selected" / ".config.json").write_text("{}")
    assert claude_global_config_path(workspace, env) == workspace / "selected" / ".config.json"
    assert not (workspace / "x").exists()


def test_ensure_trusted_updates_a_symlinked_config_in_place(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    A symlinked legacy config stays a symlink; its target receives the seed.

    Dotfile managers often link ``~/.claude/.config.json`` into a repository,
    so the atomic replace must not swap the link for a standalone file.
    """
    home = tmp_path / "home"
    _redirect_home(monkeypatch, home)
    target = tmp_path / "dotfiles" / "claude-config.json"
    target.parent.mkdir()
    target.write_text(json.dumps({"oauthAccount": {"emailAddress": "user@example.com"}}))
    link = home / ".claude" / ".config.json"
    link.parent.mkdir()
    _symlink_or_skip(link, target)

    ensure_claude_workspace_trusted(home)

    assert link.is_symlink()
    data = json.loads(target.read_text())
    assert data["oauthAccount"] == {"emailAddress": "user@example.com"}
    assert data["projects"][home.resolve().as_posix()]["hasTrustDialogAccepted"] is True


def test_display_cost_approval_popup_builds_detached_tmux_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Fires a detached ``display-popup`` at the advertised pane running the
    cost-popup module with all resolve inputs.

    Proves the modal targets the right tmux socket + pane + attached
    client (``-c``), launches :mod:`omnigent.native.native_cost_popup`, and
    forwards the session/elicitation/message plus THIS bridge's
    ``permission_hook.json`` (where the popup reads the Omnigent url/token). A
    failure means native approval would render at the wrong pane/client,
    run the wrong program, or omit an input the resolve POST needs — i.e.
    it silently wouldn't work.
    """
    monkeypatch.setattr("omnigent.native.shell.IS_WINDOWS", False)
    monkeypatch.setattr(native_cost_popup, "IS_WINDOWS", False)
    monkeypatch.setattr(native_cost_popup, "IS_WINDOWS", False)
    bridge_dir = tmp_path / "bridge"
    bridge_dir.mkdir()
    (bridge_dir / "tmux.json").write_text(
        json.dumps({"socket_path": "/tmp/x.sock", "tmux_target": "claude:0.0"}),
        encoding="utf-8",
    )
    # One client attached — display-popup must target it via ``-c`` since
    # the runner invoking the helper is not itself a tmux client.
    monkeypatch.setattr(native_cost_popup, "_list_tmux_clients", lambda _s, _t: ["/dev/pts/9"])

    captured: dict[str, Any] = {}

    class _FakePopen:
        """Records the argv/kwargs; deliberately has no ``wait()`` so the
        test fails loud if the helper ever blocks on the popup."""

        def __init__(self, args: list[str], **kwargs: Any) -> None:
            captured["args"] = args
            captured["kwargs"] = kwargs

    monkeypatch.setattr(subprocess, "Popen", _FakePopen)

    display_cost_approval_popup(
        bridge_dir,
        session_id="conv_abc123",
        elicitation_id="elicit_deadbeef",
        message="Cost $0.12 crossed the $0.10 checkpoint. Continue?",
        timeout_s=1.0,
    )

    args = captured["args"]
    # Targets the advertised socket + pane via display-popup -E (so the
    # popup closes when the script exits).
    assert args[:5] == ["tmux", "-S", "/tmp/x.sock", "display-popup", "-E"]
    # Must target the attached client explicitly; without -c the runner
    # (not a tmux client) gets "no current client" and nothing renders.
    assert args[args.index("-c") + 1] == "/dev/pts/9"
    # The pane comes from tmux.json; a wrong target would render nowhere.
    assert args[args.index("-t") + 1] == "claude:0.0"
    # Inner command runs the popup module with every resolve input.
    inner = shlex.split(args[-1])
    assert "omnigent.native.native_cost_popup" in inner
    assert "conv_abc123" in inner  # --session-id value
    assert "elicit_deadbeef" in inner  # --elicitation-id value
    assert "Cost $0.12 crossed the $0.10 checkpoint. Continue?" in inner  # --message
    # AP-routing config must point at THIS bridge's permission_hook.json so
    # the popup reads the matching ap_server_url + auth headers.
    cfg = inner[inner.index("--config-file") + 1]
    assert cfg.endswith("permission_hook.json")
    assert str(bridge_dir) in cfg
    # Detached, non-interactive stdio — the runner handler must not inherit
    # a tty or block; DEVNULL on all three proves fire-and-forget.
    assert captured["kwargs"]["stdin"] == subprocess.DEVNULL
    assert captured["kwargs"]["stdout"] == subprocess.DEVNULL
    assert captured["kwargs"]["stderr"] == subprocess.DEVNULL


def test_display_cost_approval_popup_honors_config_file_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``config_file`` override is forwarded instead of permission_hook.json.

    The runner passes a freshly-minted AP-routing snapshot here so a cost gate
    firing late in a session reads a live bearer, not the stale launch token in
    permission_hook.json. Without honoring the override the verdict POST would
    401 and silently lose the approval.
    """
    monkeypatch.setattr("omnigent.native.shell.IS_WINDOWS", False)
    monkeypatch.setattr(native_cost_popup, "IS_WINDOWS", False)
    bridge_dir = tmp_path / "bridge"
    bridge_dir.mkdir()
    (bridge_dir / "tmux.json").write_text(
        json.dumps({"socket_path": "/tmp/x.sock", "tmux_target": "claude:0.0"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(native_cost_popup, "_list_tmux_clients", lambda _s, _t: ["/dev/pts/9"])
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        subprocess, "Popen", lambda args, **kwargs: captured.setdefault("args", args)
    )
    fresh = bridge_dir / "cost_popup.json"

    display_cost_approval_popup(
        bridge_dir,
        session_id="conv_abc123",
        elicitation_id="elicit_deadbeef",
        message="continue?",
        timeout_s=1.0,
        config_file=fresh,
    )

    inner = shlex.split(captured["args"][-1])
    cfg = inner[inner.index("--config-file") + 1]
    assert cfg == str(fresh)
    assert not cfg.endswith("permission_hook.json")


def test_read_message_deltas_skips_partial_trailing_line(tmp_path: Path) -> None:
    """
    A half-written final line is not consumed until its newline lands.

    The hook writes each line with O_APPEND, but the reader can observe a
    record mid-write; it must leave the offset before the partial line so
    the next poll retries it. Fails if a torn line is parsed (data loss)
    or advances the offset past unterminated bytes (permanent loss).
    """
    bridge_dir = tmp_path / "bridge"
    bridge_dir.mkdir()
    complete = json.dumps({"message_id": "m1", "index": 0, "final": False, "delta": "done"}) + "\n"
    partial = json.dumps({"message_id": "m1", "index": 1, "final": True, "delta": "half"})  # no \n
    (bridge_dir / "message_deltas.jsonl").write_bytes((complete + partial).encode("utf-8"))

    result = read_message_deltas_from_offset(bridge_dir, 0)
    # Only the newline-terminated record is returned...
    assert [d.delta for d in result.deltas] == ["done"]
    # ...and the offset sits at the start of the partial line, so once
    # the hook finishes that line a re-read picks it up.
    assert result.byte_offset == len(complete.encode("utf-8"))


def test_claude_pane_state_distinguishes_dead_pane_from_unanswered_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    ``_claude_pane_state`` answers only from a responsive tmux server.

    An affirmed ``#{pane_dead}`` ``0`` is alive; an affirmed ``1`` is dead
    and carries ``#{pane_dead_status}`` so a clean quit (``"0"``) is
    distinguishable from a crash. A failed query (non-zero exit — unknown
    target, dead server) is dead. A probe that gets no answer within its
    budget — a tmux server starved by the same load that makes a boot
    slow — is inconclusive (``None``), so it cannot cut a slow-boot wait
    short. The probe gets the shared tmux budget, not a bespoke 1s a
    starved server outlasts.

    An answer carrying no usable flag is inconclusive too. The conditional
    format reports an unresolved target explicitly, even though tmux exits 0.
    """
    monkeypatch.setattr(claude_native_bridge, "IS_WINDOWS", False)
    responses: dict[str, Any] = {}

    def fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
        assert kwargs["timeout"] == claude_native_bridge._TMUX_SEND_TIMEOUT_S
        assert "display-message" in cmd
        assert "#{?pane_id,#{pane_dead} #{pane_dead_status},missing}" in cmd
        outcome = responses["outcome"]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr("subprocess.run", fake_run)

    def state(**kwargs: Any) -> claude_native_bridge._ClaudePaneState:
        responses["outcome"] = SimpleNamespace(stderr="", **kwargs)
        return claude_native_bridge._claude_pane_state("/tmp/sock", "claude:0.0")

    assert state(returncode=0, stdout="0 \n") == (True, False, None)
    assert state(returncode=0, stdout="1 0\n") == (False, True, "0")
    assert state(returncode=0, stdout="1 137\n") == (False, True, "137")
    # Dead, but tmux has not recorded a wait-status yet.
    assert state(returncode=0, stdout="1 \n") == (False, True, None)
    # A rejected query ends the wait without claiming the process exited.
    assert state(returncode=1, stdout="") == (False, False, None)
    assert state(returncode=0, stdout="missing\n") == (False, False, None)
    # Answered, but said nothing about the pane.
    assert state(returncode=0, stdout="\n") == (None, False, None)
    assert state(returncode=0, stdout="what\n") == (None, False, None)

    responses["outcome"] = subprocess.TimeoutExpired(cmd="tmux", timeout=1.0)
    assert claude_native_bridge._claude_pane_state("/tmp/sock", "claude:0.0") == (
        None,
        False,
        None,
    )

    responses["outcome"] = OSError("could not spawn tmux")
    assert claude_native_bridge._claude_pane_state("/tmp/sock", "claude:0.0") == (
        None,
        False,
        None,
    )


def _picker_bridge_dir(tmp_path: Path) -> Path:
    """
    Create a bridge dir advertising a tmux pane.

    :param tmp_path: Per-test temp directory.
    :returns: The bridge directory.
    """
    bridge_dir = tmp_path / "bridge"
    write_tmux_target(
        bridge_dir,
        socket_path=Path("/tmp/example/tmux.sock"),
        tmux_target="claude:0.0",
    )
    (bridge_dir / claude_native_bridge._PROMPT_READY_FILE).touch()
    return bridge_dir


@pytest.mark.parametrize(
    ("occupied_pane", "after_preflight"),
    [
        (_REVERSE_SEARCH_PANE, False),
        (_INLINE_REVERSE_SEARCH_PANE, False),
        (_MODEL_PICKER_PANE, False),
        (_SHELL_MODE_PANE, False),
        (_SHELL_MODE_PANE, True),
        (_INLINE_REVERSE_SEARCH_PANE, True),
        (_REWIND_PANE, False),
        (_SETTINGS_PANEL_PANE, False),
        (_TASK_DETAILS_PANE, False),
        (_SETTINGS_PANEL_PANE, True),
        (_TASK_DETAILS_PANE, True),
        (_WRAPPED_BTW_PANE, False),
        (_WRAPPED_BTW_PANE, True),
        (_DETAILED_TRANSCRIPT_PANE, False),
        (_DETAILED_TRANSCRIPT_PANE, True),
        (_WRAPPED_DETAILED_TRANSCRIPT_PANE, False),
    ],
    ids=[
        "reverse-search",
        "inline-reverse-search",
        "model-picker",
        "shell-mode",
        "shell-mode-after-preflight",
        "inline-search-after-preflight",
        "rewind",
        "settings-panel",
        "task-details-panel",
        "settings-after-preflight",
        "task-details-after-preflight",
        "wrapped-quick-answer",
        "wrapped-quick-answer-after-preflight",
        "detailed-transcript",
        "detailed-transcript-after-preflight",
        "wrapped-detailed-transcript",
    ],
)
def test_inject_user_message_restores_an_occupied_input_box_first(
    occupied_pane: str,
    after_preflight: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Anything occupying the composer is dismissed before typing.

    Whatever a person left up in the embedded terminal, injected
    keystrokes do not become a chat message: the ctrl+r search filters on
    them and replays an old prompt on Enter, the rewind dialog commits a
    checkpoint restore, a settings panel changes a setting, and shell mode
    hands the message to bash. The injection must dismiss the surface first
    with its documented key, restoring the empty input box, then
    deliver the message normally.
    """
    monkeypatch.setattr("omnigent.harnesses.claude_native.bridge._TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(
        "omnigent.harnesses.claude_native.bridge._CLAUDE_READY_POLL_INTERVAL_S", 0.01
    )
    bridge_dir = tmp_path / "bridge"
    write_tmux_target(
        bridge_dir,
        socket_path=Path("/tmp/example/tmux.sock"),
        tmux_target="claude:0.0",
    )
    (bridge_dir / claude_native_bridge._PROMPT_READY_FILE).touch()

    monkeypatch.setattr(claude_native_bridge, "time", _VirtualClock())
    captured: list[list[str]] = []
    first_capture = True
    # The surface covers the pane until its dismissal key; afterwards
    # the fake behaves like the live input box (paste deposits the
    # draft, Enter clears it).
    tui = {"pane": occupied_pane}
    dismiss_key = "C-o" if "Showing detailed transcript" in occupied_pane else "Escape"

    def _fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        """
        Simulate a pane whose occupying surface closes on its documented key.

        :param cmd: Argv list passed to subprocess.run.
        :param kwargs: Subprocess kwargs (ignored).
        :returns: Fake CompletedProcess; capture-pane returns the
            simulated pane, other calls return rc=0.
        """
        nonlocal first_capture
        del kwargs
        if "capture-pane" in cmd:
            if first_capture:
                first_capture = False
                if after_preflight:
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout=tui["pane"], stderr="")
        if cmd[-1] == dismiss_key:
            tui["pane"] = _composer_pane()
        if "paste-buffer" in cmd:
            tui["pane"] = _composer_pane("restore my composer")
        if cmd[-1] == "Enter":
            tui["pane"] = _composer_pane()
        captured.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("subprocess.run", _fake_run)
    inject_user_message(bridge_dir, content="restore my composer")

    tails = [cmd[-1] for cmd in captured]
    # Dismissing the surface must precede every delivery keystroke.
    assert tails[:3] == [dismiss_key, "Space", _CLEAR_ONE_ROW_COMPOSER], (
        f"Expected the occupying surface to be dismissed before the clear; got {tails}."
    )
    assert tails.count(dismiss_key) == 1
    if dismiss_key == "C-o":
        assert "Escape" not in tails
    assert tails[-1] == "Enter"


def test_statusline_shell_command_captures_and_chains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The statusLine shim captures raw stdin atomically and chains the user command.

    The captured raw file must normalize into context.json via the
    forwarder-side sync, and the chained command must receive the exact
    stdin Claude sent.
    """
    from omnigent._platform import default_shell_argv
    from omnigent.harnesses.claude_native.windows_hooks import status_shell_command

    shell_argv = status_shell_command if os.name == "nt" else default_shell_argv
    from omnigent.harnesses.claude_native.status import CONTEXT_RAW_FILE, sync_raw_status_context

    chain_out = tmp_path / "chain_out.json"
    chain_command = f"cat > {shlex.quote(chain_out.as_posix())}"
    monkeypatch.setattr(
        "omnigent.harnesses.claude_native.bridge.read_user_status_line_command",
        lambda: chain_command,
    )
    args = augment_claude_args((), bridge_dir=tmp_path)
    settings = _load_invocation_settings(args)
    command = settings["statusLine"]["command"]
    if os.name != "nt":
        assert "python" not in command, f"statusLine path must not spawn python: {command}"

    payload = json.dumps(
        {
            "context_window": {"context_window_size": 500_000},
            "model": {"id": "claude-opus-4-8"},
        }
    )
    result = subprocess.run(shell_argv(command), input=payload, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    chained = chain_out.read_text("utf-8")
    assert (chained if os.name != "nt" else chained.rstrip("\r\n")) == payload

    if os.name == "nt":
        assert json.loads((tmp_path / "context.json").read_text("utf-8")) == {
            "context_window_size": 500_000,
            "model": "claude-opus-4-8",
        }
    else:
        assert (tmp_path / CONTEXT_RAW_FILE).read_text("utf-8") == payload
        sync_raw_status_context(tmp_path, None)
    written = json.loads((tmp_path / "context.json").read_text("utf-8"))
    assert written == {"context_window_size": 500_000, "model": "claude-opus-4-8"}
