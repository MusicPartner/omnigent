"""Shell spellings that hide a gated command from the built-in policies.

Calls the real handlers, resolved through the fork patch registry, with events
shaped like the policy engine delivers them.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent._fork import patches
from omnigent.policies.builtins.github import github_policy
from omnigent.policies.builtins.orchestration import blast_radius
from omnigent.policies.windows_shell import analyze_command

patches.install()


def _event(tool: str, command: str) -> dict[str, Any]:  # type: ignore[explicit-any]
    return {"type": "tool_call", "data": {"name": tool, "arguments": {"command": command}}}


def _result(verdict: dict[str, Any] | None) -> str:  # type: ignore[explicit-any]
    return "ALLOW" if verdict is None else verdict["result"]


_BLAST_DENY = blast_radius(risky_action="DENY")


@pytest.mark.parametrize(
    ("command", "github", "blast"),
    [
        ("G=git; $G push --force", "DENY", "DENY"),
        ("G=git; ${G} push --force origin main", "DENY", "DENY"),
        # The same verdicts as ``gh pr merge 1 --admin``.
        ("G=gh; $G pr merge 1 --admin", "ASK", "DENY"),
        ("G=git; $G status", "ALLOW", "ALLOW"),
    ],
)
def test_a_literal_command_variable_is_judged_as_its_value(
    command: str, github: str, blast: str
) -> None:
    assert _result(github_policy()(_event("Bash", command))) == github
    assert _result(_BLAST_DENY(_event("Bash", command), {})) == blast


@pytest.mark.parametrize(
    ("tool", "command", "expected"),
    [
        ("PowerShell", "& (gcm git) push --force", "ASK"),
        ("PowerShell", "& (Get-Command git) push --force", "ASK"),
        ("PowerShell", '."git" push --force', "DENY"),
        ("PowerShell", "git @('push','--force')", "ASK"),
        ("PowerShell", "$a = @('push','--force'); git @a", "ASK"),
        ("PowerShell", 'echo "$(git push --force)"', "DENY"),
        ("Bash", 'echo "$(git push --force)"', "DENY"),
        ("PowerShell", "cmd /c rd/s/q C:\\", "DENY"),
        ("Bash", "cmd /c rd/s/q C:\\", "DENY"),
        ("PowerShell", "(Get-Item C:\\Users).Delete($true)", "ASK"),
        ("PowerShell", "Get-Item C:\\Users | % Delete", "ASK"),
        ("PowerShell", "Get-Item C:\\Users | ForEach-Object Delete", "ASK"),
        ("PowerShell", "robocopy C:\\empty C:\\Users /MIR", "DENY"),
        ("PowerShell", "robocopy C:\\empty C:\\work\\x /PURGE", "DENY"),
        ("PowerShell", "cmd /c for /d %d in (C:\\Users\\*) do rd /s /q %d", "DENY"),
        ("Bash", 'cmd /c "for /d %d in (C:\\Users\\*) do rd /s /q %d"', "DENY"),
    ],
)
def test_blast_radius_sees_hidden_deletes_and_pushes(
    tool: str, command: str, expected: str
) -> None:
    assert _result(_BLAST_DENY(_event(tool, command), {})) == expected


@pytest.mark.parametrize(
    ("tool", "command"),
    [
        ("PowerShell", ".\\build.ps1 -Release"),
        ("PowerShell", 'echo "$(Get-Date)"'),
        ("PowerShell", "robocopy C:\\src C:\\work\\out /E"),
        ("PowerShell", "Get-ChildItem | % Name"),
        ("PowerShell", "cmd /c dir/s x"),
        ("PowerShell", "git log -n 5"),
    ],
)
def test_blast_radius_allows_the_ordinary_forms(tool: str, command: str) -> None:
    assert _result(_BLAST_DENY(_event(tool, command), {})) == "ALLOW"


@pytest.mark.parametrize(
    ("command", "powershell", "expected"),
    [
        ('echo "a $(git push $(x) --force) b"', True, "git push '$(...)' --force"),
        ('echo "$(git push --force"', True, "git push --force"),
        ("robocopy C:\\a C:\\b /MOVE", True, "rm -rf /a"),
        ("robocopy C:\\a C:\\b /mir", True, "rm -rf /b"),
        ('cmd /c "rd/s/q x"', False, "rm -rf x"),
        ('cmd /c "for %f in (a b) do del %f"', False, "rm"),
    ],
)
def test_analyze_command_reads_hidden_commands(
    command: str, powershell: bool, expected: str
) -> None:
    assert expected in analyze_command(command, powershell=powershell).commands
