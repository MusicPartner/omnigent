"""Fork tests: what native Codex is told when Omnigent's policies cannot be asked.

Codex runs a tool call after an ``ask`` and accepts ``deny`` and ``block`` only with a reason.
An open allow window is covered by ``test_no_policy_allow_lets_installed_command_answer_in_shell``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnigent._fork.codex_native_outage import UNAVAILABLE_REASON
from omnigent.harnesses.claude_native.bridge import _TOOL_RELAY_FILE
from omnigent.harnesses.codex_native.app_server import (
    _codex_policy_hooks_settings,
    _write_codex_policy_hooks_file,
)
from omnigent.harnesses.codex_native.bridge import write_policy_hook_config
from omnigent.native import native_policy_hook
from tests.harnesses.codex_native.test_codex_native_hook import (
    _run_hook,
    bridge_dir,  # noqa: F401
)
from tests.native_hook_helpers import make_failing_client, make_verdict_client

_CALL = {"tool_name": "Bash", "tool_input": {"command": "ls"}}
_PAYLOADS: dict[str, dict[str, object]] = {
    "PreToolUse": _CALL,
    "PostToolUse": {**_CALL, "tool_response": "a.txt"},
    "UserPromptSubmit": {"prompt": "hello"},
}


@pytest.fixture
def answer(
    bridge_dir: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    """Run the hook for one event and return what Codex reads, ``None`` for no output."""
    monkeypatch.delenv(native_policy_hook.POLICY_UNAVAILABLE_ACTION_ENV, raising=False)
    monkeypatch.setattr(native_policy_hook, "_EVALUATE_POLICY_RETRY_BUDGET_S", 0.0)
    write_policy_hook_config(bridge_dir, ap_server_url="http://127.0.0.1:9", ap_auth_headers={})

    def run(event: str, client: type) -> dict[str, object] | None:
        monkeypatch.setattr(native_policy_hook.httpx, "Client", client)
        payload = {"hook_event_name": event, **_PAYLOADS[event]}
        assert _run_hook(bridge_dir, payload, monkeypatch) == 0
        output = capsys.readouterr().out
        return json.loads(output) if output else None

    return run


def test_every_registered_event_is_covered(tmp_path: Path) -> None:
    assert set(_codex_policy_hooks_settings(tmp_path, None)["hooks"]) == set(_PAYLOADS)


def test_codex_is_told_to_stop_only_a_call_whose_hook_fails(tmp_path: Path) -> None:
    """A hook that crashes, times out or prints broken JSON gives Codex no answer at all."""
    _write_codex_policy_hooks_file(tmp_path, tmp_path, None)
    hooks = json.loads((tmp_path / "hooks.json").read_text(encoding="utf-8"))["hooks"]

    on_failure = {
        event: [hook.get("onFailure") for group in groups for hook in group["hooks"]]
        for event, groups in hooks.items()
    }
    assert on_failure == {
        "PreToolUse": ["block"],
        "PostToolUse": [None, None],
        "UserPromptSubmit": [None],
    }


@pytest.mark.parametrize("mode", ["connect_error", "non_2xx", "empty_body", "malformed_json"])
def test_an_outage_stops_calls_and_prompts(answer, mode: str) -> None:
    client = make_failing_client(mode)

    call = answer("PreToolUse", client)["hookSpecificOutput"]
    assert call["hookEventName"] == "PreToolUse"
    assert call["permissionDecision"] == "deny"
    assert call["permissionDecisionReason"].startswith(UNAVAILABLE_REASON)

    prompt = answer("UserPromptSubmit", client)
    assert prompt["decision"] == "block"
    assert prompt["reason"].strip()

    # The tool has already run.
    assert answer("PostToolUse", client) is None


def test_a_relay_of_the_previous_session_without_a_direct_route_stops_the_call(
    answer,
    bridge_dir: Path,  # noqa: F811
) -> None:
    write_policy_hook_config(bridge_dir, ap_server_url="", ap_auth_headers={})
    relay = {"url": "http://127.0.0.1:9", "token": "tok", "session_id": "conv_previous"}
    (bridge_dir / _TOOL_RELAY_FILE).write_text(json.dumps(relay), encoding="utf-8")

    call = answer("PreToolUse", make_failing_client("connect_error"))["hookSpecificOutput"]
    assert call["permissionDecision"] == "deny"


def test_the_configured_deny_keeps_its_own_answer(answer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(native_policy_hook.POLICY_UNAVAILABLE_ACTION_ENV, "deny")

    output = answer("PreToolUse", make_failing_client("empty_body"))
    assert output == native_policy_hook.fail_closed_hook_output("PreToolUse")


@pytest.mark.parametrize(
    ("verdict", "decision"),
    [
        # The server holds the request while the approval card is open, then answers one of these.
        ({"result": "POLICY_ACTION_ALLOW"}, None),
        ({"result": "POLICY_ACTION_DENY", "reason": "Declined"}, ("deny", "Declined")),
        # A server that hands the ask itself to the hook.
        ({"result": "POLICY_ACTION_ASK"}, ("deny", None)),
    ],
)
def test_a_verdict_of_a_policy_is_unchanged(
    answer, verdict: dict[str, object], decision: tuple[str, str | None] | None
) -> None:
    output = answer("PreToolUse", make_verdict_client(verdict))
    call = output and output["hookSpecificOutput"]
    assert (
        call and (call["permissionDecision"], call.get("permissionDecisionReason"))
    ) == decision
