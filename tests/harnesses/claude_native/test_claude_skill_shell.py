"""Policies judge the shell commands that Claude Code runs while it loads a skill."""

from __future__ import annotations

import json
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from omnigent._fork.claude_skill_shell import cover_skill_commands
from omnigent.harnesses.claude_native import bridge, caller_settings
from omnigent.onboarding import harness_install, harness_readiness, harness_report
from omnigent.runner import native
from omnigent.runner.native import orchestration
from tests.harnesses.claude_native.test_caller_settings import _instance, validator  # noqa: F401
from tests.runner.helpers import NullServerClient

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
    monkeypatch.setattr("omnigent._platform.resolve_cli_binary", lambda command: command)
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
    ("command", "version", "covered_by"),
    [
        ("claude", "2.1.332", "hook"),
        ("C:/tools/claude.exe", "2.1.358", "hook"),
        ("claude", "2.1.331", "setting"),
        ("claude", None, "setting"),
        ("company-wrapper", "9.0.0", "setting"),
    ],
)
def test_an_older_claude_gets_the_setting_and_never_the_unknown_hook(
    bridge_dir: Path,
    claude_version: dict[str, str | None],
    command: str,
    version: str | None,
    covered_by: str,
) -> None:
    claude_version["version"] = version
    path = _settings(bridge_dir)
    before = json.loads(path.read_text("utf-8"))

    cover_skill_commands(bridge_dir, command)

    after = json.loads(path.read_text("utf-8"))
    assert ("PreSkillShellCommand" in after["hooks"]) is (covered_by == "hook")
    assert (after.pop("disableSkillShellExecution", False)) is (covered_by == "setting")
    after["hooks"].pop("PreSkillShellCommand", None)
    assert after == before


@pytest.mark.parametrize("version", ["2.1.332", None])
@pytest.mark.asyncio
async def test_the_session_shows_that_its_skill_commands_are_off(
    monkeypatch: pytest.MonkeyPatch,
    validator: AsyncMock,  # noqa: F811
    bridge_dir: Path,
    claude_version: dict[str, str | None],
    tmp_path: Path,
    version: str | None,
) -> None:
    claude_version["version"] = version
    _settings(bridge_dir)

    async def create(*_args: object, **_options: object) -> str:
        await caller_settings.prepare_claude_caller_settings(
            _instance(tmp_path, []), bridge_dir=bridge_dir, args_start=0
        )
        return "view"

    post = AsyncMock()
    monkeypatch.setattr(orchestration, "_auto_create_claude_terminal", create)
    monkeypatch.setattr(orchestration, "_post_native_launch_notice", post)
    client = NullServerClient()
    ctx = orchestration.NativeLaunchContext(
        "conv_abc", Mock(), lambda *_args: None, server_client=client
    )

    # The launch table resolves the adapter from the package.
    assert await native._launch_claude(ctx) == "view"

    if version:
        post.assert_not_awaited()
        return
    post.assert_awaited_once()
    sent = post.await_args.kwargs
    assert (sent["session_id"], sent["server_client"]) == ("conv_abc", client)
    assert sent["code"] == "claude_skill_shell_off"
    assert "2.1.332 or later" in sent["notice"]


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
            assert "run `claude update` on that machine" in hint
            assert "2.1.332 or newer" in hint
            assert (version or "version cannot be read") in hint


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
