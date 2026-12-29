"""Policies judge the shell commands that Claude Code runs while it loads a skill."""

from __future__ import annotations

import json
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from omnigent._fork import claude_children, claude_skill_shell
from omnigent._fork.claude_skill_shell import cover_skill_commands
from omnigent.harnesses.claude_native import bridge, caller_settings, forwarder

# fork_copilot_install binds resolve_cli_binary on import, so import it before a test replaces it.
from omnigent.onboarding import (
    fork_copilot_install,  # noqa: F401
    harness_install,
    harness_readiness,
    harness_report,
)
from omnigent.runner import native
from omnigent.runner.native import orchestration
from tests.harnesses.claude_native.test_caller_settings import _instance, validator  # noqa: F401
from tests.server.conftest import app, client, mock_llm, runtime_init  # noqa: F401
from tests.server.helpers import create_test_session

_COMMAND = "git push --force"
_PAYLOAD = {
    "hook_event_name": "PreSkillShellCommand",
    "tool_name": "Bash",
    "tool_input": {"command": _COMMAND},
    "command_name": "x",
}


@pytest.fixture
def bridge_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A bridge folder where the hook's own process also looks for it."""
    root = tmp_path / bridge._BRIDGE_ROOT.relative_to(bridge._TRUSTED_PARENT)
    monkeypatch.setattr(bridge, "_TRUSTED_PARENT", tmp_path)
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", root)
    return bridge.prepare_bridge_dir("conv_abc", bridge_id="bridge_skill", workspace=tmp_path)


@pytest.fixture
def claude_version(monkeypatch: pytest.MonkeyPatch) -> dict[str, str | None]:
    """What ``claude --version`` reports."""
    reported: dict[str, str | None] = {"version": "2.1.332"}
    monkeypatch.setattr(
        "omnigent._platform.resolve_cli_binary", lambda command, **_options: command
    )
    monkeypatch.setattr(
        "omnigent.onboarding.harness_install._harness_cli_version_string",
        lambda *_args, **_options: reported["version"],
    )
    return reported


def _settings(bridge_dir: Path, server: str | None = "http://127.0.0.1:9") -> Path:
    bridge.augment_claude_args((), bridge_dir=bridge_dir, ap_server_url=server)
    return bridge_dir / bridge._INVOCATION_SETTINGS_FILE


@pytest.mark.parametrize(
    ("status", "verdict", "reason"),
    [
        (200, {"result": "POLICY_ACTION_ALLOW"}, None),
        (200, {"result": "POLICY_ACTION_DENY", "reason": "no force push"}, "no force push"),
        # The server holds an ask until a person answers; one that still arrives is a denial.
        (200, {"result": "POLICY_ACTION_ASK", "reason": "needs approval"}, "needs approval"),
        (404, {}, "Omnigent policy evaluation unavailable"),
    ],
    ids=["allow", "deny", "ask", "unavailable"],
)
def test_the_registered_hook_answers_with_the_policy_verdict(
    bridge_dir: Path,
    claude_version: dict[str, str | None],
    status: int,
    verdict: dict[str, str],
    reason: str | None,
) -> None:
    asked: list[dict] = []

    class PolicyServer(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            body = json.dumps(verdict).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), PolicyServer) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        path = _settings(bridge_dir, f"http://127.0.0.1:{server.server_address[1]}")
        cover_skill_commands(bridge_dir, "claude")
        [group] = json.loads(path.read_text("utf-8"))["hooks"]["PreSkillShellCommand"]
        [hook] = group["hooks"]
        # This process's temp folder is not the bridge's, as Claude's need not be.
        assert not bridge_dir.is_relative_to(Path(tempfile.gettempdir()) / bridge_dir.parts[-3])
        result = subprocess.run(
            [hook["command"], *hook["args"]],
            input=json.dumps(_PAYLOAD),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        server.shutdown()

    assert result.returncode == 0, result.stderr
    assert hook["onFailure"] == "block"
    event = asked[0]["event"]
    assert event["type"] == "PHASE_TOOL_CALL"
    assert (event["data"]["name"], event["data"]["arguments"]) == ("Bash", {"command": _COMMAND})
    if reason is None:
        assert result.stdout == ""
    else:
        answer = json.loads(result.stdout)["hookSpecificOutput"]
        assert answer["permissionDecision"] == "deny"
        assert reason in answer["permissionDecisionReason"]


@pytest.mark.parametrize(
    ("command", "version", "covered_by", "blocks"),
    [
        ("claude", "2.1.332", "hook", True),
        ("C:/tools/claude.exe", "2.1.358", "hook", True),
        ("claude", "2.1.331", "setting", False),
        # Not known to be old: the oldest supported one already blocks on a failed hook.
        ("claude", None, "setting", True),
        ("claude", "unreadable", "setting", True),
        ("company-wrapper", "9.0.0", "setting", True),
    ],
)
def test_an_older_claude_gets_the_setting_and_never_the_unknown_hook(
    bridge_dir: Path,
    claude_version: dict[str, str | None],
    command: str,
    version: str | None,
    covered_by: str,
    blocks: bool,
) -> None:
    claude_version["version"] = version
    path = _settings(bridge_dir)
    before = json.loads(path.read_text("utf-8"))

    cover_skill_commands(bridge_dir, command)

    after = json.loads(path.read_text("utf-8"))
    assert ("PreSkillShellCommand" in after["hooks"]) is (covered_by == "hook")
    assert (after.pop("disableSkillShellExecution", False)) is (covered_by == "setting")
    after["hooks"].pop("PreSkillShellCommand", None)
    calls = [hook for group in after["hooks"]["PreToolUse"] for hook in group["hooks"]]
    blocking = [hook for hook in calls if hook.pop("onFailure", None) == "block"]
    # Only the policy hook of a tool call blocks when it fails, never the one of a message.
    assert ["evaluate-policy" in str(hook) for hook in blocking] == [True] * blocks
    assert after == before


def _loaded_skill(text: str, meta: bool = True) -> dict[str, object]:
    """What Claude Code records when a skill is loaded, or when a person writes *text*."""
    record = {"type": "user", "uuid": f"u-{abs(hash((text, meta)))}", "isMeta": meta}
    return {**record, "message": {"role": "user", "content": [{"type": "text", "text": text}]}}


LOST = "Status: [shell command execution disabled by policy]"


@pytest.mark.parametrize(
    ("version", "used", "told"),
    [
        # A start with a slow or wrapped Claude Code worked: nothing to say yet.
        (None, [], False),
        ("2.1.296", [], False),
        (None, [_loaded_skill("Write short sentences.")], False),
        (None, [_loaded_skill(LOST, meta=False)], False),
        (None, [_loaded_skill(LOST), _loaded_skill(LOST + "!")], True),
        # The person's own settings switched them off.
        ("2.1.332", [_loaded_skill(LOST)], False),
    ],
)
async def test_the_session_says_once_that_a_skill_lost_its_commands(
    monkeypatch: pytest.MonkeyPatch,
    validator: AsyncMock,  # noqa: F811
    bridge_dir: Path,
    claude_version: dict[str, str | None],
    client: httpx.AsyncClient,  # noqa: F811
    tmp_path: Path,
    version: str | None,
    used: list[dict[str, object]],
    told: bool,
) -> None:
    claude_version["version"] = version
    _settings(bridge_dir)

    async def create(*_args: object, **_options: object) -> str:
        await caller_settings.prepare_claude_caller_settings(
            _instance(tmp_path, []), bridge_dir=bridge_dir, args_start=0
        )
        return "view"

    monkeypatch.setattr(orchestration, "_auto_create_claude_terminal", create)
    session_id = (await create_test_session(client))["id"]
    ctx = orchestration.NativeLaunchContext(
        session_id, Mock(), lambda *_args: None, server_client=client
    )

    async def stored() -> list[dict[str, object]]:
        page = await client.get(f"/v1/sessions/{session_id}/items", params={"order": "asc"})
        return page.json()["data"]

    # The launch table resolves the adapter from the package.
    assert await native._launch_claude(ctx) == "view"
    assert await stored() == []

    transcript = tmp_path / "session.jsonl"
    state = forwarder.TranscriptForwardState(transcript, line_cursor=0, byte_offset=0)
    asked = {**_loaded_skill("Use the skill", meta=False), "uuid": "asked"}
    # Each skill is used in a turn of its own.
    for record in (asked, *used):
        with transcript.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record) + "\n")
        state = await forwarder._forward_available_items(
            client=client,
            session_id=session_id,
            bridge_dir=bridge_dir,
            agent_name="claude-native-ui",
            state=state,
            retry_tracker=forwarder._PostRetryTracker(),
            dedupe=forwarder._ForwardDedupeState(),
        )

    first, *rest = await stored()
    assert (first["type"], first["role"]) == ("message", "user")
    notes = [item for item in rest if item["type"] == "error"]
    assert [(note["code"], note["level"]) for note in notes] == (
        [("claude_skill_shell_off", "info")] if told else []
    )


async def test_the_session_says_it_when_a_sub_agents_skill_lost_a_command(
    monkeypatch: pytest.MonkeyPatch, bridge_dir: Path, claude_version: dict[str, str | None]
) -> None:
    claude_version["version"] = None
    path = _settings(bridge_dir)
    cover_skill_commands(bridge_dir, "claude")
    transcript = path.parent / "agent-a1.jsonl"
    transcript.write_text(json.dumps(_loaded_skill(LOST)) + "\n", encoding="utf-8")
    post = AsyncMock()
    monkeypatch.setattr(claude_skill_shell, "post_note", post)
    forward = claude_skill_shell._forward_subagent(AsyncMock(), forwarder)

    for offset in (transcript.stat().st_size, 0):
        await forward(
            client=None,
            parent_session_id="conv_abc",
            bridge_dir=bridge_dir,
            subagents_dir=path.parent,
            entry=SimpleNamespace(subagent_id="a1", byte_offset=offset),
        )

    post.assert_awaited_once()
    assert post.await_args.args == (None, "conv_abc")


async def test_a_sandboxed_session_is_read_only_inside_its_own_folder(
    monkeypatch: pytest.MonkeyPatch, bridge_dir: Path, claude_version: dict[str, str | None]
) -> None:
    claude_version["version"] = None
    path = _settings(bridge_dir)
    cover_skill_commands(bridge_dir, "claude")
    transcript = path.parent / "agent-a1.jsonl"
    message = {"role": "assistant", "model": "claude-haiku-4-5", "content": []}
    reply = {"type": "assistant", "effort": "high", "message": message}
    records = [json.dumps(record) + "\n" for record in (_loaded_skill(LOST), reply)]
    transcript.write_text("".join(records), encoding="utf-8")
    assert claude_children._read_child(transcript, None) == ("high", None)
    refused = bridge.REFUSE_TRANSCRIPT_READS
    monkeypatch.setattr(bridge, "sandboxed_transcript_root", lambda _: refused)
    post = AsyncMock()
    monkeypatch.setattr(claude_skill_shell, "post_note", post)

    await claude_skill_shell._tell_if_left_out(Mock(), "conv_abc", bridge_dir, transcript, 0)

    post.assert_not_awaited()
    assert claude_children._read_child(transcript, refused) == (None, None)


@pytest.mark.parametrize("missing", ["session", "server"])
def test_a_command_nobody_could_judge_is_blocked(
    bridge_dir: Path, claude_version: dict[str, str | None], missing: str
) -> None:
    path = _settings(bridge_dir)
    cover_skill_commands(bridge_dir, "claude")
    [group] = json.loads(path.read_text("utf-8"))["hooks"]["PreSkillShellCommand"]
    file = bridge._CONFIG_FILE if missing == "session" else bridge._PERMISSION_HOOK_FILE
    (bridge_dir / file).unlink()

    result = subprocess.run(
        [group["hooks"][0]["command"], *group["hooks"][0]["args"]],
        input=json.dumps(_PAYLOAD),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )

    # Claude Code blocks the command on a failing hook, and runs it on a silent one.
    assert result.returncode == 1
    assert "could not check" in result.stderr


def test_a_session_without_policies_keeps_its_settings(
    bridge_dir: Path, claude_version: dict[str, str | None]
) -> None:
    claude_version["version"] = "2.1.161"
    path = _settings(bridge_dir, server=None)
    before = path.read_bytes()

    cover_skill_commands(bridge_dir, "claude")

    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_a_persons_own_hooks_stay_beside_the_policy_hook(
    validator: AsyncMock,  # noqa: F811
    bridge_dir: Path,
    claude_version: dict[str, str | None],
    tmp_path: Path,
) -> None:
    own = {"matcher": "Bash", "hooks": [{"type": "command", "command": "own-check"}]}
    path = _settings(bridge_dir)
    caller = json.dumps({"hooks": {"PreSkillShellCommand": [own]}})
    # The form ``omnigent claude`` starts with a configured provider.
    wrapper = ["-u", "ANTHROPIC_API_KEY", "claude"]
    instance = _instance(tmp_path, [*wrapper, "--settings", caller, "--settings", str(path)])
    instance.command = "env"

    await caller_settings.prepare_claude_caller_settings(
        instance, bridge_dir=bridge_dir, args_start=len(wrapper), selected_command="claude"
    )

    merged = json.loads((instance.private_dir / "claude-caller-settings.json").read_text("utf-8"))
    policy = json.loads(path.read_text("utf-8"))["hooks"]["PreSkillShellCommand"]
    assert merged["hooks"]["PreSkillShellCommand"] == [own, *policy]
    validator.assert_awaited_once()


@pytest.fixture
def claude_on_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """A host with a ``claude`` on ``PATH`` and a terminal multiplexer."""
    for module in ("omnigent._platform", "omnigent.onboarding.harness_install"):
        monkeypatch.setattr(f"{module}.resolve_cli_binary", lambda command, **_kw: command)
    monkeypatch.setattr(
        harness_readiness, "native_harness_terminal_supported", lambda _harness: True
    )


@pytest.mark.parametrize(
    ("version", "supported"),
    [("2.1.161", False), ("2.1.331", False), ("2.1.332", True), ("2.1.358", True), (None, False)],
    ids=["old-minimum", "one-below", "minimum", "above", "unread"],
)
@pytest.mark.usefixtures("claude_on_the_host")
def test_the_host_starts_no_claude_code_older_than_the_minimum(
    claude_version: dict[str, str | None], version: str | None, supported: bool
) -> None:
    claude_version["version"] = version
    row = harness_report._probe_harness(
        "anthropic", harness_install.harness_install_spec("anthropic")
    )

    assert row.minimum_version == "2.1.332"
    assert row.updatable is True
    assert harness_readiness.harness_is_configured("claude-native") is supported
    assert (harness_install.missing_harness_cli("claude-native") is None) is supported
    assert harness_install.harness_cli_installed("anthropic") is supported
    assert harness_install.harness_cli_version("anthropic") == (version, ">=2.1.332")
    for harness in ("claude-native", "native-claude"):
        hint = harness_install.harness_setup_hint(harness)
        if supported:
            assert "claude update" not in hint
        else:
            assert "run `claude update` on that host" in hint
            assert "2.1.332 or newer" in hint
            assert (version or "version cannot be read") in hint


@pytest.mark.parametrize(
    ("version", "found"), [("2.1.300", "2.1.300"), (None, "of an unreadable version")]
)
@pytest.mark.usefixtures("claude_on_the_host")
def test_a_sub_agents_refusal_names_both_versions_and_the_update(
    claude_version: dict[str, str | None], version: str | None, found: str
) -> None:
    claude_version["version"] = version
    spec = harness_install.missing_harness_cli("claude-native")
    assert spec is not None
    # ``sys_session_send`` quotes the hint only when there is no npm package.
    assert spec.package is None
    assert spec.install_hint == (
        f"`claude update`. Found Claude Code {found}, needed is 2.1.332 or newer"
    )


@pytest.mark.parametrize(
    ("choice", "updates", "continues"),
    [(0, True, True), (0, False, True), (1, True, True), (-1, True, False)],
    ids=["update", "update-fails", "decline", "escape"],
)
@pytest.mark.usefixtures("claude_on_the_host")
def test_setup_goes_on_to_the_credentials_without_the_update(
    monkeypatch: pytest.MonkeyPatch,
    claude_version: dict[str, str | None],
    choice: int,
    updates: bool,
    continues: bool,
) -> None:
    from omnigent import cli_config

    claude_version["version"] = "2.1.331"
    titles: list[str] = []
    installs: list[str] = []

    def select(title: str, _options: list[str], **_kw: object) -> int:
        titles.append(title)
        # The second menu is the list of credentials; Escape leaves it.
        return choice if len(titles) == 1 else -1

    def install(family: str) -> bool:
        installs.append(family)
        return updates

    monkeypatch.setattr("omnigent.onboarding.interactive.select", select)
    monkeypatch.setattr(harness_install, "install_harness_cli", install)
    monkeypatch.setattr(cli_config, "_load_global_config", dict)

    cli_config._manage_harness_providers("anthropic")

    assert "2.1.331" in titles[0] and "2.1.332 or newer" in titles[0]
    assert len(titles) == (2 if continues else 1)
    assert installs == (["anthropic"] if choice == 0 else [])


@pytest.mark.usefixtures("claude_on_the_host")
def test_a_claude_code_too_slow_to_say_its_version_is_not_refused(
    monkeypatch: pytest.MonkeyPatch, claude_version: dict[str, str | None]
) -> None:
    def times_out(*_args: object, raise_on_timeout: bool = False, **_options: object) -> None:
        if raise_on_timeout:
            raise subprocess.TimeoutExpired("claude", 10)

    monkeypatch.setattr(harness_install, "_harness_cli_version_string", times_out)

    assert harness_readiness.harness_is_configured("claude-native")
    assert harness_install.missing_harness_cli("claude-native") is None


@pytest.mark.usefixtures("claude_on_the_host")
def test_the_claude_sdk_is_not_held_to_the_terminals_minimum(
    claude_version: dict[str, str | None],
) -> None:
    claude_version["version"] = "2.1.161"

    assert harness_readiness.harness_is_configured("claude-sdk") is True
    assert harness_install.missing_harness_cli("claude-sdk") is None
    assert "claude update" not in harness_install.harness_setup_hint("claude-sdk")


@pytest.mark.usefixtures("claude_on_the_host")
def test_an_old_claude_code_is_not_named_before_a_missing_terminal(
    monkeypatch: pytest.MonkeyPatch, claude_version: dict[str, str | None]
) -> None:
    claude_version["version"] = "2.1.161"
    monkeypatch.setattr(
        harness_readiness, "native_harness_terminal_supported", lambda _harness: False
    )

    assert "claude update" not in harness_install.harness_setup_hint("claude-native")
