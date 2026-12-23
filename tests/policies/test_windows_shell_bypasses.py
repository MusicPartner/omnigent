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


def _strictest(command: str) -> str:
    """The strictest PowerShell verdict of the push, directory and delete policies."""
    event = _event("PowerShell", command)
    verdicts = [
        _result(github_policy(write_repos=[])(event)),
        _result(block_working_dir_changes()(event)),
        _result(_BLAST_DENY(event, {})),
    ]
    return max(verdicts, key=["ALLOW", "ASK", "DENY"].index)


@pytest.mark.parametrize(
    "command",
    [
        "gci | group Extension | Sort-Object @{e='Count';Descending=$true}",
        "gci | Sort-Object @{e='Length';Descending=$true}, @{e='Name'}, Extension",
        "gci | Sort-Object @{\n  e = 'Length' # size\n  Descending=$true\n}",
        "gci | Select-Object Name,@{n='KB';e={$_.Length / 1KB}}",
        "gci $(gl) | Sort-Object @{e='Length';Descending=$true}",
        "gci | % { [pscustomobject]@{Name=$_.Name;Size=$_.Length} }",
        "$h = [ordered]@{'a b'=$x;c=@{d='}';e=$true}}",
        '$h = @{a=$x.Trim();b="Bearer $t"}',
        "$h = @{a=(gci x)\nb=$true\nc=@('x','y');d=$x[0]}",
        "$_.Substring(0,$_.Length)",
        "$env:X.Substring(0,$n)",
        "$_.Name.Substring(0,$_.Name.IndexOf('x'))",
        "$_.Substring(0, [Math]::Min(250, $_.Length))",
        "gc f.txt | % { $_.Trim().Substring(0,$n) }",
        "Write-Output @{a=1} git push --force",  # only arguments
    ],
)
def test_a_read_only_hashtable_or_nested_method_call_is_allowed(command: str) -> None:
    assert _strictest(command) == "ALLOW"


@pytest.mark.parametrize(
    "form",
    [
        # The value of an entry is a statement.
        "$h = @{a=RUN}",
        "$h = @{a=\nRUN}",
        "$h = @{a=<# c #>RUN}",
        "$h = @{'x=1'=RUN;b=$true}",
        "$h = @{a=1\nb=RUN}",
        "$h = @{a=$x=RUN}",
        "$h = @{a=1 | RUN}",
        "$h = @{a=@{b=RUN};c=$true}",
        "[pscustomobject]@{a=$true;b=RUN}",
        "$x.Foo(@{a=RUN})",
        # Brackets, script blocks and strings, in a value and in a key.
        "$h = @{a=(RUN);b=$true}",
        "$h = @{a=$(RUN);b=$true}",
        "$h = @{a=@(1,(RUN))}",
        '$h = @{a="$(RUN)";b=$true}',
        "$h = @{(RUN)=1}",
        '$h = @{"$(RUN)"=$x}',
        "gci | Sort-Object @{e={RUN};Descending=$true}",
        "gci | Select-Object Name,@{n='x';e={RUN}}",
        "gci | Select-Object Name,@{n=RUN}",
        # Method arguments.
        "$x.Foo(1,(RUN))",
        "$x.Foo(1,{RUN})",
        '$x.Foo(1,"$(RUN)")',
        "$x.Foo($y.Bar($n,(RUN)))",
        # What follows, also where a quoted, commented or missing bracket is not the end.
        "$h = @{a='}';b=$true}; RUN",
        "$h = @{a=1 # }\nb=$true}; RUN",
        "$h = @{a=@'\n}\n'@;b=$true}; RUN",
        "$h = @{a=1;b=$true; RUN",
        "$h = @{a=1;b=$true}}; RUN",
        "Write-Output @{a=1}\rRUN",
        "$x.Foo($n,'a)'); RUN",
        "$x.Foo($n\nRUN",
        "x@{RUN}",
        # ``rm =x`` looks like the next key, but the brackets before it are not what they seem.
        "$h = @{a=1 |\nrm =x,C:\\Users -Recurse -Force}",
        "$h = @{a=$x#{\n}\nrm =x,C:\\Users -Recurse -Force\n$y#}",
        "$h = @{a=foo --% {\n}\nrm =x,C:\\Users -Recurse -Force\nfoo --% }",
    ],
)
def test_a_command_in_or_after_a_hashtable_or_method_call_is_found(form: str) -> None:
    assert _strictest(form.replace("RUN", "git push --force")) == "DENY"
    assert _strictest(form.replace("RUN", "Remove-Item -Recurse -Force C:\\Users")) == "DENY"


@pytest.mark.parametrize(
    "command",
    [
        "$h = @{a=& $x;b=1}",
        "$h = @{a=. $x}",
        "$h = @{a=gci x | Remove-Item}",
        "$h = @{a=[Diagnostics.Process]::Start('c');b=1}",
        "$h = @{a=$x.Delete();b=1}",
        "$h = @{a=$sb.Invoke();b=1}",
        "$h = @{a='function:cd';b=1}",
        "$x.Foo(1,[IO.File]::Delete('f'))",
        "$x.Foo(1,'function:cd')",
        "$x.Foo(1,$y.Delete())",
        "$x.Foo(1,$sb.Invoke())",
        "$x.'Delete'(1,$n)",
        "$x.Foo(1,$y.ForEach('Delete'))",
        # No rule names ``$y[0].Delete()``; the question about its neighbour stays.
        "$h = @{a=1;b=$true}; $y[0].Delete()",
        # The hashtable may choose what the listing returns.
        "gci x @{a=1} | Remove-Item",
        "$h = @{a=1;b=$true",
        "$h = @{a=1;b=$true;c=1",
        "$h = @{a=@'\n}\n'@;b=$true}",
        "$x.Foo(1,$n",
    ],
)
def test_a_hashtable_or_method_call_that_hides_what_runs_asks(command: str) -> None:
    assert _strictest(command) == "ASK"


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
