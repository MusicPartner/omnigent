"""Fork-owned tests for acp_executor, kept out of the upstream test file."""

from __future__ import annotations

import pytest

from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor


def test_command_argv_preserves_windows_path_backslashes(monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows, ``shlex.split`` must not treat ``\\`` as an escape char.

    POSIX-mode splitting (the default) strips backslashes, turning
    ``C:\\Users\\me\\agent.py`` into ``C:Usersmeagent.py`` -- a corrupted path
    that made the real Windows agent binary/script unresolvable and the
    subprocess exit immediately (observed as "ACP subprocess closed stdout").
    """
    from omnigent import _platform

    command = r"C:\Users\me\python.exe C:\Users\me\agent.py"
    monkeypatch.setattr(_platform, "IS_WINDOWS", True)
    ex = AcpExecutor(AcpAgentConfig(command=command))
    assert ex._argv == [r"C:\Users\me\python.exe", r"C:\Users\me\agent.py"]

    # Elsewhere the upstream POSIX split is unchanged.
    monkeypatch.setattr(_platform, "IS_WINDOWS", False)
    assert AcpExecutor(AcpAgentConfig(command="agent 'two words'"))._argv == ["agent", "two words"]


@pytest.mark.parametrize(
    ("is_windows", "tool_call", "expected"),
    [
        # The Copilot CLI titles a command with the command text itself.
        (True, {"title": "Remove-Item -Recurse x", "kind": "execute"}, "PowerShell"),
        (False, {"title": "Remove-Item -Recurse x", "kind": "execute"}, "Remove-Item -Recurse x"),
        (True, {"title": "Reading x", "kind": "read"}, "Reading x"),
    ],
)
def test_execute_requests_are_named_for_the_windows_shell(
    monkeypatch: pytest.MonkeyPatch,
    is_windows: bool,
    tool_call: dict[str, str],
    expected: str,
) -> None:
    from omnigent import _platform

    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    ex = AcpExecutor(AcpAgentConfig(command="x"))
    raw_input = {"command": "Remove-Item -Recurse x"}

    name, args = ex._extract_tool_call({"toolCall": {**tool_call, "rawInput": raw_input}})

    assert (name, args) == (expected, raw_input)


def test_a_recursive_delete_from_an_acp_agent_is_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent import _platform
    from omnigent.policies.builtins.orchestration import blast_radius

    monkeypatch.setattr(_platform, "IS_WINDOWS", True)
    ex = AcpExecutor(AcpAgentConfig(command="x"))
    command = "Remove-Item -Recurse -Force C:\\"
    name, args = ex._extract_tool_call(
        {"toolCall": {"title": command, "kind": "execute", "rawInput": {"command": command}}}
    )

    verdict = blast_radius()({"type": "tool_call", "data": {"name": name, "arguments": args}}, {})

    assert verdict is not None and verdict["result"] == "DENY"
