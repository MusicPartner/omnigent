"""Fork-owned Windows tests for copilot_executor, kept out of the upstream test file."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.inner.copilot_executor import CopilotExecutor
from tests.inner.test_copilot_executor import _install_fake_copilot, _user


@pytest.mark.parametrize("store_first", [False, True])
async def test_windows_native_powershell_reaches_copilot_child(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store_first: bool
) -> None:
    from omnigent.inner import windows_powershell

    state = _install_fake_copilot(monkeypatch, [[]])
    native = tmp_path / "Program Files" / "PowerShell" / "7"
    native.mkdir(parents=True)
    (native / "pwsh.exe").touch()
    original_path = str(tmp_path / "existing-tools")
    if store_first:
        store = tmp_path / "WindowsApps"
        store.mkdir()
        (store / "pwsh.exe").touch()
        original_path = f"{store};{original_path}"
    monkeypatch.setattr(windows_powershell, "IS_WINDOWS", True)
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "Program Files"))
    monkeypatch.delenv("ProgramW6432", raising=False)
    monkeypatch.setenv("PATH", original_path)
    monkeypatch.setenv("OMNIGENT_TEST_PARENT_VALUE", "preserved")
    ex = CopilotExecutor(github_token="fixture-token")
    _ = [event async for event in ex.run_turn([_user("hi")], [], "")]
    child_env = state["client_kwargs"][0]["runtime"]["env"]
    assert child_env["PATH"] == f"{native.resolve()};{original_path}"
    assert child_env["OMNIGENT_TEST_PARENT_VALUE"] == "preserved"
    assert os.environ["PATH"] == original_path
    await ex.close()


async def permission_policy_input(
    monkeypatch: pytest.MonkeyPatch, request: object
) -> dict[str, object]:
    """What policies are asked about a Copilot permission request."""
    from tests.inner.test_copilot_executor import _verdict

    _install_fake_copilot(monkeypatch)
    executor = CopilotExecutor(github_token="test-token")
    seen: list[dict[str, object]] = []

    async def evaluate(_phase: str, data: dict[str, object]) -> object:
        seen.append(data)
        return _verdict("POLICY_ACTION_DENY")

    executor._policy_evaluator = evaluate
    await executor._on_permission_request(request, {})
    (data,) = seen
    return data


@pytest.mark.parametrize(("is_windows", "expected_name"), [(True, "PowerShell"), (False, "shell")])
async def test_copilot_shell_request_reaches_policies_as_powershell(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool, expected_name: str
) -> None:
    """The Copilot CLI runs shell commands with PowerShell on Windows."""
    from omnigent import _platform
    from tests.inner.test_copilot_executor import _perm_request

    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)

    shell = _perm_request("shell", fullCommandText="$n = 3")
    assert await permission_policy_input(monkeypatch, shell) == {
        "name": expected_name,
        "arguments": {"kind": "shell", "fullCommandText": "$n = 3", "command": "$n = 3"},
    }
    fetch = _perm_request("mcp", tool_name="fetch")
    assert await permission_policy_input(monkeypatch, fetch) == {
        "name": "fetch",
        "arguments": {"kind": "mcp"},
    }


async def test_copilot_shell_variables_are_not_asked_but_deletes_are_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The renamed request gets the Windows shell verdicts end to end."""
    from omnigent import _platform
    from omnigent.policies.builtins.orchestration import blast_radius
    from tests.inner.test_copilot_executor import _perm_request

    monkeypatch.setattr(_platform, "IS_WINDOWS", True)
    evaluate = blast_radius()

    async def verdict(command: str) -> dict[str, str] | None:
        request = _perm_request("shell", fullCommandText=command)
        data = await permission_policy_input(monkeypatch, request)
        return evaluate({"type": "tool_call", "data": data}, {})

    allowed = await verdict('$n = 3; Write-Output "COUNT=$n"')
    assert allowed is None or allowed["result"] == "ALLOW"
    denied = await verdict("Remove-Item -Recurse -Force C:\\")
    assert isinstance(denied, dict) and denied["result"] == "DENY"


@pytest.mark.skipif(os.name != "nt", reason="Windows path spellings")
async def test_copilot_windows_write_paths_reach_policies_relative_to_the_worktree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Copilot names Windows write targets with backslashes; policies see the same paths."""
    from tests.inner.test_copilot_executor import _perm_request, _verdict

    _install_fake_copilot(monkeypatch)
    root = tmp_path / "worktree"
    root.mkdir()
    executor = CopilotExecutor(cwd=str(root), github_token="test-token")
    seen: list[str] = []

    async def evaluate(phase: str, event: dict[str, dict[str, str]]) -> object:
        seen.append(event["arguments"]["path"])
        return _verdict("POLICY_ACTION_ALLOW")

    executor._policy_evaluator = evaluate
    outside = tmp_path / "outside.txt"
    cases = [
        (str(root / "src" / "a.py"), "src/a.py"),
        ("src\\b.py", "src/b.py"),
        (str(outside), outside.resolve().as_posix()),
    ]
    for path, expected in cases:
        decision = await executor._on_permission_request(_perm_request("write", fileName=path), {})
        assert decision.kind == "approve-once"
        assert seen[-1] == expected


@pytest.mark.skipif(os.name != "nt", reason="Windows path spellings")
@pytest.mark.parametrize("path", ["\\\\192.0.2.1\\share\\x.txt", "//192.0.2.1/share/x.txt"])
async def test_copilot_windows_unc_write_paths_are_refused_before_resolving(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path: str
) -> None:
    """Resolving a UNC path would contact its host before any policy runs."""
    from tests.inner.test_copilot_executor import _perm_request

    _install_fake_copilot(monkeypatch)
    executor = CopilotExecutor(cwd=str(tmp_path), github_token="test-token")
    decision = await executor._on_permission_request(_perm_request("write", fileName=path), {})
    assert decision.kind == "reject"
