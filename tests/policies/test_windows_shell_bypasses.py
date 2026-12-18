"""Shell spellings that hide a gated command from the built-in policies.

Calls the real handlers, resolved through the fork patch registry, with events
shaped like the policy engine delivers them.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnigent._fork import patches
from omnigent.policies.builtins.github import github_policy
from omnigent.policies.builtins.orchestration import blast_radius, read_only_os, worktree_guard
from omnigent.policies.builtins.working_dir import block_working_dir_changes
from omnigent.policies.windows_shell import analyze_command
from omnigent.policies.windows_wrappers import _windows_allowed_dirs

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
        ("G=git; echo hi; $G push --force", "DENY", "DENY"),
        ("$PYTHON -m pytest", "ALLOW", "ALLOW"),
        ('"$EDITOR" notes.txt', "ALLOW", "ALLOW"),
        ("${RUNNER} build", "ALLOW", "ALLOW"),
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
        ("PowerShell", "$a = @('push','--force'); git @a", "DENY"),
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


_CD_IN_WORK = block_working_dir_changes(allowed_dirs=["C:\\work"])


@pytest.mark.parametrize(
    ("tool", "command", "expected"),
    [
        # A bare drive switch changes the directory, also through cmd and subst.
        ("PowerShell", "D:", "DENY"),
        ("PowerShell", "cmd /c D:", "DENY"),
        ("PowerShell", 'cmd /c "D: && dir"', "DENY"),
        ("Bash", "cmd /c D:", "DENY"),
        ("PowerShell", "subst X: C:\\ ; X:", "DENY"),
        # A parameter value bound with a colon is the target.
        ("PowerShell", "Set-Location -Path:C:\\work\\x", "ALLOW"),
        ("PowerShell", "Set-Location -LiteralPath:C:\\work\\x", "ALLOW"),
        ("PowerShell", "Set-Location -Path:D:\\x", "DENY"),
        # Git Bash spellings of an allowed Windows directory, in either drive-letter case.
        ("Bash", "cd /C/work/x", "ALLOW"),
        ("Bash", "cd /c/work/x", "ALLOW"),
        ("Bash", "cd C:/work/x", "ALLOW"),
        ("Bash", "cd /D/work", "DENY"),
        ("Bash", "cd /C/workshop", "DENY"),
    ],
)
def test_working_dir_gate_reads_drive_switches_and_drive_spellings(
    tool: str, command: str, expected: str
) -> None:
    assert _result(_CD_IN_WORK(_event(tool, command))) == expected


@pytest.mark.parametrize(
    ("entry", "spellings"),
    [
        ("C:\\work", ["/c/work", "/C/work", "C:/work", "/c/work", "c:/work"]),
        ("D:\\", ["/d", "/D", "D:/", "d:/"]),
        ("/srv/repo", ["/srv/repo"]),
    ],
)
def test_windows_allowed_dirs_lists_each_spelling(entry: str, spellings: list[str]) -> None:
    assert _windows_allowed_dirs(entry) == list(dict.fromkeys(spellings))


_INDENTED_PATCH = "*** Begin Patch\n  *** Update File: src/a.py\n\t*** Add File: ../escape.py\n"


@pytest.mark.parametrize(
    ("tool", "command", "expected"),
    [
        ("apply_patch", _INDENTED_PATCH, "DENY"),
        ("Bash", f"apply_patch <<'EOF'\n{_INDENTED_PATCH}EOF", "DENY"),
        ("Bash", f"cd repo && apply_patch <<'EOF'\n{_INDENTED_PATCH}EOF", "DENY"),
        ("shell", ["apply_patch", _INDENTED_PATCH], "DENY"),
        ("shell", ["bash", "-lc", f"applypatch <<'EOF'\n{_INDENTED_PATCH}EOF"], "DENY"),
        ("Bash", "apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: src/a.py\nEOF", "ALLOW"),
        ("Bash", "apply_patch < change.patch", "DENY"),
        ("Bash", "grep -rn apply_patch src", "ALLOW"),
    ],
)
def test_worktree_guard_gates_apply_patch_paths_and_shell_statements(
    tool: str, command: str | list[str], expected: str
) -> None:
    event = {"type": "tool_call", "data": {"name": tool, "arguments": {"command": command}}}
    assert _result(worktree_guard()(event, {})) == expected


@pytest.mark.parametrize(
    "command",
    ["apply_patch <<'EOF'\n*** Begin Patch\n*** Add File: x.py\nEOF", "./bin/apply_patch.exe < p"],
)
def test_read_only_os_denies_apply_patch_through_a_shell(command: str) -> None:
    assert _result(read_only_os()(_event("Bash", command), {})) == "DENY"
