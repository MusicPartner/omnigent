"""Fork tests: Codex shell calls on Windows reach the policy server as PowerShell."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnigent import _platform
from omnigent.harnesses.codex_native import hook
from omnigent.harnesses.codex_native.windows_hook_dialect import apply_platform_tool_names
from omnigent.native import shell as native_shell
from omnigent.policies.builtins.orchestration import blast_radius


def _request(hook_event: str, tool: str, command: str) -> dict[str, object]:
    payload = {
        "hook_event_name": hook_event,
        "tool_name": tool,
        "tool_input": {"command": command},
    }
    request = hook.hook_payload_to_evaluation_request(hook_event, payload)
    assert isinstance(request, dict)
    return request["event"]


@pytest.mark.parametrize(("is_windows", "expected"), [(True, "PowerShell"), (False, "Bash")])
def test_codex_shell_call_is_named_for_the_host_shell(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool, expected: str
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)

    assert _request("PreToolUse", "Bash", "$n = 3")["data"]["name"] == expected
    assert _request("PostToolUse", "Bash", "$n = 3")["request_data"]["name"] == expected
    assert _request("PreToolUse", "apply_patch", "x")["data"]["name"] == "apply_patch"


@pytest.mark.parametrize("request_body", [None, "text", {}, {"event": None}, {"event": {}}])
def test_a_request_without_a_tool_call_is_unchanged(
    monkeypatch: pytest.MonkeyPatch, request_body: object
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", True)
    assert apply_platform_tool_names(request_body) == request_body
    # A call the hook could not name keeps its shape.
    unnamed = {"event": {"data": {"name": None}, "request_data": "text"}}
    assert apply_platform_tool_names(unnamed) == {
        "event": {"data": {"name": None}, "request_data": "text"}
    }


def test_powershell_variables_pass_and_deletes_are_still_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", True)
    evaluate = blast_radius()

    def verdict(command: str) -> dict[str, str] | None:
        event = _request("PreToolUse", "Bash", command)
        return evaluate({"type": "tool_call", "data": event["data"]}, {})

    allowed = verdict('$n = 3; foreach ($i in 1..$n) { $i }; Write-Output "COUNT=$n"')
    assert allowed is None or allowed["result"] == "ALLOW"
    denied = verdict("$target = 'C:'; Remove-Item -Recurse -Force C:\\")
    assert denied is not None and denied["result"] == "DENY"


def test_windows_policy_hook_runs_the_patched_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hook must import ``hook`` as a module (``python -m`` skips fork patches)."""
    from omnigent.harnesses.codex_native import app_server, hook_windows

    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    command = app_server._codex_policy_hook_command(Path("C:/bridge"), "C:/Python/python.exe")

    assert " -m omnigent.harnesses.codex_native.hook_windows evaluate-policy " in command
    # Hook discovery matches the upstream module name as a substring.
    assert app_server._POLICY_HOOK_MODULE in command
    assert hook_windows.main is hook.main
