"""Shell spellings that hide a gated command from the built-in policies.

Calls the real handlers, resolved through the fork patch registry, with events
shaped like the policy engine delivers them.
"""

from __future__ import annotations

import re
import time
from typing import Any

import pytest

from omnigent._fork import patches
from omnigent.policies import windows_shell
from omnigent.policies.builtins._shell import UnsupportedShellSyntax, split_command_segments
from omnigent.policies.builtins.github import github_policy
from omnigent.policies.builtins.gitlab import gitlab_policy
from omnigent.policies.builtins.orchestration import blast_radius, read_only_os, worktree_guard
from omnigent.policies.builtins.working_dir import block_working_dir_changes
from omnigent.policies.windows_shell import analyze_command
from omnigent.policies.windows_shell_redirections import (
    bash_statements,
    without_redirections,
)
from omnigent.policies.windows_shell_text import (
    closing_bracket,
    exact_powershell,
    expandable_string,
)
from omnigent.policies.windows_shell_variables import variable_arguments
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
        ("Bash", "for a in 1; do A=b nohup git push --force; done", "DENY"),
        ("Bash", "time git push --force$(x; y", "DENY"),
        ("Bash", "for a in 1; do find build -delete; done", "DENY"),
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


_POLICIES = {
    "push": github_policy(write_repos=[]),
    "directory": block_working_dir_changes(),
    "delete": lambda event: blast_radius()(event, {}),
    "dangerous command": lambda event: _BLAST_DENY(event, {}),
}


def _decisions(command: str, tool: str = "PowerShell") -> dict[str, str]:
    """Each policy's decision about a command."""
    event = _event(tool, command)
    return {name: _result(policy(event)) for name, policy in _POLICIES.items()}


def _decisions_without_forms(command: str) -> dict[str, str]:
    """The decisions when no hashtable or method call is read as one argument."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(windows_shell, "_PS_UNCERTAIN", re.compile(""))
        # A reading made with the other pattern must not be remembered.
        patch.setattr(windows_shell, "_read_command", windows_shell._read_command.__wrapped__)
        return _decisions(command)


@pytest.mark.parametrize(
    "command",
    [
        "gci | group Extension | Sort-Object @{e='Count';Descending=$true}",
        "gci | Sort-Object @{e={$_.Length};Descending=$true}, @{e='Name'} | select -First 5",
        "gci | Sort-Object @{e='Length'\n  Descending=$true\n} -Unique",
        "gci | Select-Object Name,@{n='x';e=$true}",
        "gci | % { [pscustomobject]@{Name=$_.Name;Size=$_.Length} }",
        "$h = [ordered]@{'a b'=$x;c=@{d='}';e=$true}}",
        '$h = @{a=-1.5;b="Bearer $t"}',
        "$_.Substring(0,[Math]::Min(250,$_.Length))",
        "$a = $_.Name.Substring(0,$_.Name.IndexOf('x'))",
        "if ($s.StartsWith($a,$b)) { gc f.txt | % { $_.Substring(0,$n) } }",
    ],
)
def test_a_read_only_hashtable_or_method_call_is_allowed(command: str) -> None:
    assert set(_decisions(command).values()) == {"ALLOW"}
    assert "ASK" in _decisions_without_forms(command).values()


_PUSH = "git -c k=v push --force origin main"
_DELETE = "Remove-Item k=v,C:\\Users -Recurse -Force"


@pytest.mark.parametrize(
    "command",
    [
        "[int]$n = 5",
        "[int] $n = 5",
        "gps | % { $line = [string]$_.CommandLine; $line }",
        "[string[]]$names = gci -Name",
        "[void]$list.Add(1)",
        "$ids = [Collections.Generic.List[string]]$x",
    ],
)
def test_a_typed_variable_is_allowed(command: str) -> None:
    assert set(_decisions(command).values()) == {"ALLOW"}


@pytest.mark.parametrize("run", [_PUSH, _DELETE, "cd C:\\x"])
@pytest.mark.parametrize(
    "form",
    [
        "[string]$x = RUN",
        "[string] $x = RUN",
        "$x = [string]$(RUN)",
        "[string]$(RUN)",
        "[string]$x; RUN",
        "[int[]][object]$x = RUN",
    ],
)
def test_a_type_does_not_hide_a_command(form: str, run: str) -> None:
    command = form.replace("RUN", run)
    assert _decisions(command) == _decisions(re.sub(r"(\[[a-z\[\]]+\])+ ?(?=\$)", "", command))
    assert _decisions(command) != _decisions("$x")


@pytest.mark.parametrize(
    "command",
    ["$s = [scriptblock]$x; & $s", "& ([scriptblock]$x)", ". ([string]$x)", "[string]$x | iex"],
)
def test_a_typed_value_that_runs_is_still_asked_about(command: str) -> None:
    assert "ASK" in _decisions(command).values()


@pytest.mark.parametrize("run", [_PUSH, _DELETE])
@pytest.mark.parametrize(
    "form",
    [
        "$h = @{a=\ngci C:\\Users -Recurse | Remove-Item -Force}",
        "$h = @{gci = gci C:\\Users -Recurse | Remove-Item -Force}",
        "$h = @{a = $x =\n RUN}",
        "$h = @{a = $x +=\n RUN}",
        "ForEach-Object -InputObject @{a=1}{ RUN }",
        "Measure-Command @{a=1}{ RUN }",
        "ForEach-Object -InputObject '$'{ @{b=1}; RUN }",
        'ForEach-Object -InputObject "$"{ @{b=1}; RUN }',
        "ForEach-Object -InputObject $${ @{b=1}; RUN }",
        "ForEach-Object -InputObject `${ @{b=1}; RUN }",
        "$x.Foo(1)# @{\nRUN\n$y.Foo(1)#}",
        "foo (1)# @{\nRUN\nfoo (1)#}",
        "$h = @{a=1}#'\nRUN\n$h = @{a=1}#'",
        "$x = @{a=1}RUN",
        "ForEach-Object -InputObject '$'{ @{b=1}; git push}",
        # Not a hashtable but a script block or a later line, which runs ``cd``.
        "switch (1) { [ordered]@{cd = 'C:\\x'} }",
        "foo a,\n[ordered]@{cd = 'C:\\x'}",
        "foo a `\r\n[ordered]@{cd = 'C:\\x'}",
        "foo {x} [ordered]@{cd = 'C:\\x'}",
        "foo [ordered]@{cd = 'C:\\x'}",
        "foo x@{cd = 'C:\\x'}",
        "foo { $x# @{a=1\ncd = 'C:\\x'\n}",
        "foo { bar --% @{a=1\ncd = 'C:\\x'\n}",
        # The quotes are out of step: what looks like the string of ``a`` runs ``cd``.
        "${a'b}; foo '} @{b=$true;a='; cd C:\\x; foo '};'",
        # Spellings that no form may hold.
        "$h = @{a=1;\rb=$true}",
        "$h = @{a=\u2018x\u2019;b=$true}",
        "foo @'\n'; @{a=1;b=$true}\n'@",
        "foo @{a=1} -x:[Diagnostics.Process]::Start('c')",
        "foo @{a=1} -x cd C:\\x",
        # Only the question about ``1,$n`` or ``b=$true`` stops the command beside it.
        "$h = @{a=$x.Foo(1,$n);b=Start-Process calc}",
        "$h = @{a=1;b=$true}; $h = @{a=Start-Process calc}",
        "$h = $x.Foo($y.Foo(1,$n)), [Diagnostics.Process]::Start('c')",
        # What the table or the string tells a later stage or a call.
        "gci x @{a=1} | Remove-Item",
        "@{gci = 'C:\\Users'} | Remove-Item",
        "$h = @{a='function:cd';b=$true}",
        "$x.ForEach('Delete',$n)",
        "$x.'Delete'(1,$n)",
        "$x.Foo(1,[IO.File]::Delete('f'))",
        "$h = @{" + "a=$true;" * 600 + "}",  # longer than a form may be
    ],
)
def test_a_form_that_may_run_a_command_is_judged_as_before(form: str, run: str) -> None:
    command = form.replace("RUN", run)
    assert _decisions(command) == _decisions_without_forms(command)


@pytest.mark.parametrize(
    "slot",
    [
        "$h = @{SLOT = 1}",
        "$h = @{SLOT}",
        "$h = @{a=SLOT}",
        "$h = @{a = 1; b = SLOT}",
        "$h = @{a=1\nSLOT\nc=1}",
        "$h = @{a=@{b=SLOT}}",
        "$h = @{a={ SLOT }}",
        "$h = [ordered]@{a=SLOT}",
        "[pscustomobject]@{a=1;b=SLOT}",
        "$x.Foo(SLOT)",
        "$x.Foo(1, SLOT)",
        "$x.Foo(1,[Math]::Min(1,SLOT))",
        "$h = @{a=1}SLOT",
        "$h = @{a=1} SLOT",
        "$h = @{a=1};SLOT",
        "$h = @{a=1}\nSLOT",
        "foo @{a=1},SLOT",
        "foo @{a=1} | SLOT",
        "foo { @{a=1} }SLOT",
        "$x.Foo(1)SLOT",
        "SLOT @{a=1}",
        "SLOT\n[ordered]@{a=1}",
    ],
)
def test_no_slot_of_a_form_hides_a_command(slot: str) -> None:
    payloads = [
        run
        for command in (_PUSH, _DELETE, "gci C:\\Users -Recurse | Remove-Item", "cd C:\\x")
        for run in (
            command,
            f"$y = {command}",
            f"$y =\n{command}",
            f"1\n{command}",
            f"1; {command}",
            f"1 | {command}",
            f"1 # }}'\n{command}",
            f"1# }}\n{command}\n1#",
            f"'x' {command}",
            f"'\n{command}\n'",
            f"'}}';{command}",
            f'"$({command})"',
            f"({command})",
            f"$({command})",
            f"{{ {command} }}",
            f"& {{ {command} }}",
            f"@{{b={command}}}",
            f"@'\n'}}\n'@\n{command}",
        )
    ]
    for payload in payloads:
        command = slot.replace("SLOT", payload)
        assert _decisions(command) == _decisions_without_forms(command), command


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


@pytest.mark.parametrize(
    ("powershell", "text"),
    [
        pytest.param(True, "a;(" * 16_000, id="nested brackets"),
        pytest.param(True, "]" * 100_000, id="closing brackets"),
        pytest.param(True, '$x."' + "$" * 100_000, id="unclosed computed method"),
        pytest.param(True, "$a," * 33_000, id="variable list"),
        pytest.param(True, ". " * 50_000, id="dots"),
        pytest.param(True, "[a[" + "][a[" * 25_000, id="types"),
        pytest.param(False, "git " + "${" * 50_000, id="unclosed variables"),
        pytest.param(False, "if " * 33_000 + "git $f", id="keywords"),
        pytest.param(False, "$(" * 50_000, id="substitutions"),
    ],
)
def test_a_long_repeated_text_is_read_in_linear_time(powershell: bool, text: str) -> None:
    start = time.perf_counter()
    analyze_command(text, powershell=powershell)
    assert time.perf_counter() - start < 15  # each took far longer when read in quadratic time


_LONG = "ab; " * 12_000


@pytest.mark.parametrize(
    ("powershell", "text", "asks"),
    [
        # The same text is read once.
        pytest.param(False, f"a='{_LONG}'; " + 'bash -c "$a";' * 4000, False, id="bash -c"),
        pytest.param(True, f"$a='{_LONG}'; " + "cmd /c $a;" * 5000, False, id="cmd /c"),
        pytest.param(False, f"a='{_LONG}'; " + "$a x;" * 10_000, True, id="command"),
        pytest.param(True, "$a='b'" + ",'b'" * 12_000 + "; git" + " $a" * 16_000, True, id="git"),
        pytest.param(True, "$a='b'" + ",'b'" * 12_000 + "; rm" + " $a" * 16_000, True, id="rm"),
        pytest.param(False, "find . -exec " * 7600 + "ls", True, id="find -exec"),
        pytest.param(
            False,
            f"a='{_LONG}'; " + "".join(f"bash -c 'x{n}=1'; bash -c \"$a\";" for n in range(1000)),
            True,
            id="bash -c with a new value",
        ),
    ],
)
def test_a_text_that_is_used_many_times_is_read_in_time_or_asked_about(
    powershell: bool, text: str, asks: bool
) -> None:
    start = time.perf_counter()
    reasons = analyze_command(text, powershell=powershell).unanalysable
    assert time.perf_counter() - start < 15
    assert ("the command repeats too much text" in reasons) is asks


def test_a_repeated_text_keeps_the_decision_of_its_first_reading() -> None:
    push = "echo a; " * 300 + "git push --force"
    assert _decisions(f"a='{push}'; " + 'bash -c "$a";' * 300, "Bash")["push"] == "DENY"
    push = "git push --force origin" + " a" * 1000
    assert _decisions(f"a='{push}'; " + "$a x;" * 300, "Bash")["push"] == "DENY"
    # A repeated text is no reason to ask about the shell that a pipe feeds.
    assert _decisions('a=\'dir\'; x | cmd //c "$a"; y | cmd //c "$a"', "Bash")["push"] == "ALLOW"


@pytest.mark.parametrize(
    ("levels", "command", "expected"),
    [
        (3, "git push --force", "DENY"),
        (5, "git push --force", "ASK"),
        (200, "git push --force", "ASK"),
        (3, "pwd", "ALLOW"),
    ],
)
@pytest.mark.parametrize("form", ["x={}", "echo {}", 'echo "{}"'])
def test_a_deep_substitution_is_read_or_asked_about(
    form: str, levels: int, command: str, expected: str
) -> None:
    text = form.format("$(echo " * levels + f"$({command})" + ")" * levels)
    assert _decisions(text, "Bash")["dangerous command"] == expected


@pytest.mark.parametrize(
    ("argument", "expected"),
    [
        ("'Name'", "ALLOW"),
        (' "Name" ', "ALLOW"),
        ("'ToString', 'x'", "ALLOW"),
        ("{ $_.Name }", "ALLOW"),
        ("'Delete'", "ASK"),
        ("'delete', $true", "ASK"),
        ("$name", "ASK"),
        ('"$name"', "ASK"),
        ('"Del`ete"', "ASK"),
        ("'Del' + 'ete'", "ASK"),
        ("('Delete')", "ASK"),
        ("'Name", "ASK"),
    ],
)
def test_foreach_asks_only_for_a_risky_or_computed_name(argument: str, expected: str) -> None:
    decisions = _decisions(f"$x.ForEach({argument})")
    assert set(decisions.values()) == {expected}


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("$a=@('push','--force'); git $a", "DENY"),
        ("$a='push','--force'; & git.exe $a origin main", "DENY"),
        ("$a='--force'; git push ${a} origin main", "DENY"),
        ("$c='push'; git $c origin main --force", "DENY"),
        ("$m='-XDELETE'; gh api $m repos/o/r", "DENY"),
        ("git $x --force origin main", "ASK"),
        ("git -c a=b $x", "ASK"),
        ("$x='push'; $x=$y; git $x --force", "ASK"),
        ("gh pr $x 1", "ASK"),
        ("gh $x 1", "ASK"),
        ("gh api $m repos/o/r", "ASK"),
        ("$b='main'; git push origin $b", "ASK"),
        ("git log $x", "ALLOW"),
        ("git show $sha; git diff $a $b -- $f", "ALLOW"),
        ("git add $f; git checkout $b", "ALLOW"),
        ("git commit -m $message", "ALLOW"),
        ("$f='a.txt'; git add $f", "ALLOW"),
        ("gh pr view $n --json title", "ALLOW"),
        ("gh browse $n", "ALLOW"),
        ('gh api "repos/$o/$r/pulls" --jq $q', "ALLOW"),
    ],
)
def test_a_powershell_variable_in_an_argument_is_judged(command: str, expected: str) -> None:
    assert _decisions(command)["push"] == expected


@pytest.mark.parametrize(
    "form",
    [
        "out=$({})",
        "echo $({})",
        "echo a$({} 2>&1)b",
        "echo `{}`",
        'echo "`{}`"',
        "cat <({})",
        "for a in 1; do x=$({}); done",
        "x=$(echo $({}))",
        "(x=$({}))",
        "x=$(({}) )",
    ],
)
def test_a_substitution_does_not_hide_a_command(form: str) -> None:
    decisions = _decisions(form.format("git push --force origin main"), "Bash")
    assert decisions["dangerous command"] == "DENY"


@pytest.mark.parametrize(
    "command",
    [
        "out=$(git status)",
        "n=$((n + 1))",
        "x=$(ls | wc -l)",
        "for f in $(git ls-files); do x; done",
    ],
)
def test_a_read_only_substitution_is_not_dangerous(command: str) -> None:
    assert _decisions(command, "Bash")["dangerous command"] == "ALLOW"


@pytest.mark.parametrize(
    "receiver",
    [
        "bash",
        "sh",
        "sudo bash",
        "A=b /bin/bash -eu",
        "bash -euo pipefail",
        "bash -",
        "bash /dev/stdin a",
        "bash -s -- a",
        "bash --norc 2>&1 | tail",
        "tee x | sh > out.txt",
        "{ bash; }",
        "(bash)",
        "pwsh 2>&1",
        "sudo cmd",
    ],
)
def test_text_sent_to_a_shell_asks(receiver: str) -> None:
    decisions = _decisions(f"cat a.txt | {receiver}", "Bash")
    assert set(decisions.values()) == {"ASK"}


@pytest.mark.parametrize("receiver", ["bash", "sh", "bash 2>&1", "& bash -x"])
def test_text_sent_to_a_shell_from_powershell_asks(receiver: str) -> None:
    decisions = _decisions(f"'a' | {receiver}", "PowerShell")
    assert set(decisions.values()) == {"ASK"}


@pytest.mark.parametrize(
    "command",
    [
        "yes | bash install.sh",
        "yes | bash -x install.sh 2>&1",
        "yes | bash -o pipefail install.sh",
        "bash -s -- a < install.sh",
        "yes || bash",
        "cat a.txt | bash -n",
        "cat a.txt | bash -c 'wc -l'",
        "cat a.txt | bash --version",
        "echo bash | cat",
    ],
)
def test_a_shell_that_does_not_run_its_input_is_not_dangerous(command: str) -> None:
    assert _decisions(command, "Bash")["dangerous command"] == "ALLOW"


@pytest.mark.parametrize(
    ("tool", "command"),
    [
        ("Bash", 'c="PUSH"; bash -c "$c"'),
        ("Bash", 'c="PUSH"; bash -lc "$c" 2>&1 | tail'),
        ("Bash", 'c="PUSH"; sudo sh -c "${c}"'),
        ("Bash", 'c="PUSH"; $c'),
        ("Bash", 'c="PUSH"; time $c 2>&1'),
        ("Bash", 'c="PUSH"; $c || true'),
        ("Bash", 'c="git push"; $c --force origin main'),
        ("Bash", 'c="PUSH"; eval "$c"'),
        ("Bash", 'c="PUSH"; pwsh -c "$c"'),
        ("Bash", 'c="PUSH"; cmd //c "$c" 2>&1'),
        ("Bash", 'c="PUSH"; bash -c "$c"; c=ls'),
        ("Bash", 'c="PUSH"; pwsh -c "$c" 2>&1; c=ls'),
        ("Bash", 'c=ls; if x; then c="PUSH"; fi; $c'),
        ("Bash", 'c=ls; for i in 1 2; do $c; c="PUSH"; done'),
        ("Bash", 'export c="PUSH"; $c'),
        ("Bash", "c=\"PUSH\" bash -c '$c'"),
        ("PowerShell", "$c='PUSH'; cmd /c $c"),
        ("PowerShell", "$c='PUSH'; pwsh -c $c"),
        ("PowerShell", "$c='PUSH'; pwsh $c 2>&1"),
        ("PowerShell", "$c='PUSH'; bash -c $c"),
        ("PowerShell", "$c='PUSH'; $o = cmd /c ${c}"),
    ],
)
def test_a_known_text_that_is_the_whole_command_is_read(tool: str, command: str) -> None:
    decisions = _decisions(command.replace("PUSH", "git push --force origin main"), tool)
    assert decisions["push"] == decisions["dangerous command"] == "DENY"


@pytest.mark.parametrize(
    ("tool", "command"),
    [
        ("Bash", 'bash -c "$c"'),
        ("Bash", "$c"),
        ("Bash", "if x; then $c; fi"),
        ("Bash", 'echo "$($c)"; x=$(ls; $c)'),
        ("Bash", 'eval "$c"'),
        ("Bash", 'pwsh -c "$c"'),
        ("Bash", 'cmd //c "$c"'),
        ("Bash", 'bash -c "$host"'),
        ("Bash", 'eval "$pid"'),
        ("Bash", "command $c"),
        ("Bash", "sudo -u command -v $c"),
        ("Bash", "command -v $c && $c"),
        ("Bash", "c=ls; read c; $c"),
        ("Bash", 'c=ls; c+=" x"; $c'),
        ("Bash", "c=ls; c=$d; $c"),
        ("Bash", "c=ls; for c in 'a b' d; do $c; done"),
        ("PowerShell", "cmd /c $c"),
        ("PowerShell", "pwsh -c $c"),
        ("PowerShell", "$c='ls'; $c+=' x'; pwsh -c $c"),
        ("PowerShell", "bash -c $c"),
    ],
)
def test_an_unknown_text_that_is_the_whole_command_asks(tool: str, command: str) -> None:
    assert _decisions(command, tool)["dangerous command"] == "ASK"


@pytest.mark.parametrize(
    ("tool", "command"),
    [
        ("Bash", 'c="git status"; $c'),
        ("Bash", 'c="git status"; bash -c "$c"'),
        ("Bash", "$PYTHON -m pytest"),
        ("Bash", 'EXE="C:/Program Files/x/x.exe"; "$EXE" --version'),
        ("Bash", "n=$(( $a )); (( $b )); files=($c); files+=( $d )"),
        ("Bash", "case $a in $b) ls;; esac; case $a in ($c) ls;; esac"),
        ("Bash", "for f in $a; do echo $f; done; [[ $b ]] && ls"),
        ("Bash", '"${cmd[@]}"; f() { "$@"; }'),
        ("Bash", "if ($ok) { ls } elseif ($a) { ls }; while ($b) { ls }"),
        ("Bash", "cat > a.ps1 <<'EOF'\n\"$($a | b)\"; $c\nEOF"),
        ("Bash", "pwsh -c '$PSVersionTable'"),
        ("Bash", "command -v $c; command -V ${c}"),
        ("Bash", "for c in ruff mypy; do command -v $c || echo $c; done"),
        ("Bash", "if ! command -v $c >/dev/null 2>&1; then echo no; fi"),
        ("Bash", "time -p"),
        ("Bash", "bash -c 'x; time -p'"),
        ("PowerShell", "$c='git status'; cmd /c $c"),
        ("PowerShell", "$c='ls -la'; bash -c $c 2>&1"),
        ("PowerShell", "pwsh -c $PSVersionTable"),
        ("PowerShell", "$c='git status'; pwsh -c $c"),
        ("PowerShell", "$c; pwsh -c '$PSVersionTable'"),
        ("PowerShell", "pwsh -NoProfile -c '$x.Length'"),
    ],
)
def test_a_variable_that_is_no_dangerous_command_is_allowed(tool: str, command: str) -> None:
    assert _decisions(command, tool)["dangerous command"] == "ALLOW"


_CMD_PREFIXES = [
    "",
    "@",
    "@ ",
    "call ",
    "if exist build ",
    'if exist "a b" ',
    "if not exist build ",
    "if errorlevel 1 ",
    "if not defined X ",
    "if /i not %a%==b ",
    'if "%a%"=="" ',
    'if "%a%"=="b c" ',
    "if a == b ",
    "if %a% geq 3 ",
    "if exist a if exist b @call ",
    "if exist a (dir) else ",
    "for %d in (a b) do @if exist %d ",
]


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize("prefix", _CMD_PREFIXES)
@pytest.mark.parametrize(
    ("command", "policy"),
    [
        ("rmdir /s /q build", "dangerous command"),
        ("git push --force", "push"),
        ("cd /d D:\\x", "directory"),
        ("D:", "directory"),
    ],
)
def test_a_cmd_condition_does_not_hide_a_command(
    tool: str, prefix: str, command: str, policy: str
) -> None:
    text = f"{prefix}{command}".replace('"', "'" if tool == "Bash" else '""')
    if tool == "Bash" and "'" in text:
        text = f"{prefix}{command}".replace('"', '\\"')
    for flag in ("/c", "//c"):
        assert _decisions(f'cmd {flag} "{text}"', tool)[policy] == "DENY"


@pytest.mark.parametrize(
    "command",
    [
        "rmdir //s //q build",
        "rd //S //Q C:/Users",
        "del //s //q C:/Users",
        "del //f/s //q C:/Users",
        "if exist build rmdir //s //q build",
    ],
)
def test_doubled_cmd_switches_are_switches(command: str) -> None:
    assert _decisions(f"cmd //c {command}", "Bash")["dangerous command"] == "DENY"


@pytest.mark.parametrize(
    "command",
    [
        "cmd //c dir //b",
        "cmd //c del //q a.txt",
        'cmd /c "if exist a.txt type a.txt"',
        'cmd /c "if not exist out mkdir out"',
        'cmd /c "call build.cmd"',
        'cmd /c "@echo off & call :main"',
        'cmd /c "if exist x (git status) else git log -1"',
        'cmd /c "if"',
        'cmd /c "if exist"',
        'cmd /c "call"',
    ],
)
def test_a_read_only_cmd_condition_is_allowed(command: str) -> None:
    assert set(_decisions(command, "Bash").values()) == {"ALLOW"}


_PLAIN_PUSH = "git push --force origin main"
_PLAIN_DELETE = "Remove-Item C:\\Users -Recurse -Force"


@pytest.mark.parametrize("run", [_PLAIN_PUSH, _PLAIN_DELETE])
@pytest.mark.parametrize(
    "form",
    [
        "$x = 1\rRUN",
        "foo @'\nit's\n'@\nRUN\n'x'",
        'foo @"\nsay "x\n"@\nRUN\n"x"',
        "foo -x:@'\nit's\n'@\nRUN\n'x'",
        "foo (1)#'\nRUN\n#'",
        "$x#'\nRUN\n#'",
        "$x[0]#'\nRUN\n#'",
        "foo --% '\nRUN\n#'",
        'foo (1)--% "\nRUN',
        "foo ${a'b}\nRUN\n'x'",
        "[hashtable[]]@{a=RUN}",
        "foo -P:@{a=RUN}",
        "$h['k'] =@{a=RUN}",
        "$h = @{b=1;a=RUN}",
        'pwsh -c "a`nRUN"',
        'bash -c "a`nRUN"',
        # What a keyword or an assignment to more than a plain variable runs.
        "return RUN",
        "1 | % { return RUN }",
        "$x = return RUN",
        "foreach ($x in RUN) {}",
        "[int] $x =RUN",
        "($a, $b) = RUN",
        "` RUN",
        "foo -Recurse`\nRUN",
        "foo -Recurse`;RUN",
        "]#'\nRUN\n#'",
        "1+@'\n'\n'@\nRUN",
        ":a'\nRUN\n#'",
        "<--% '\nRUN\n#'",
        "foo $${ RUN }",
        "$x.\na = RUN",
        "foo & . RUN",
        "$x[\n0\n] =RUN",
    ],
)
def test_a_command_is_seen_behind_every_form_that_powershell_ends(form: str, run: str) -> None:
    event = _event("PowerShell", form.replace("RUN", run))
    assert _result(_BLAST_DENY(event, {})) == "DENY"
    if run == _PLAIN_PUSH:
        assert _result(github_policy()(event)) == "DENY"


def test_a_list_goes_on_behind_a_comma_at_the_line_end() -> None:
    command = "Remove-Item a,\n# more\nC:\\Users -Recurse -Force"
    assert _result(_BLAST_DENY(_event("PowerShell", command), {})) == "DENY"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("$x[0].Delete()", "ASK"),
        ("$x.$m()", "ASK"),
        ("$x::Delete()", "ASK"),
        ("$x.ForEach('Delete')", "ASK"),
        ("$x.'Delete'()", "ASK"),
        ("$x?.Delete()", "ASK"),
        ("$x. Delete()", "ASK"),
        ("foo $x<#'#>\ngit status", "ASK"),  # a comment, or part of the word
        (".1#'\ngit status\n#'", "ASK"),
        ("$x[0].Name.ToLower()", "ALLOW"),
        ("$x.ForEach({ $_.Name })", "ALLOW"),
        ("$x.Where({ $_.a -eq 1 }).Name", "ALLOW"),
        ("Write-Output '$x[0].Delete()'", "ALLOW"),
        ('Write-Output "a`nb"', "ALLOW"),
        ("git commit -m @'\nfix: it's done\n'@", "ALLOW"),
        ("$h = @{\n  a = 1\n  b = Get-Date\n}; $h.a", "ALLOW"),
        ("Get-Content a.txt # it's here", "ALLOW"),
        ("function f { return $a }; f", "ALLOW"),
    ],
)
def test_a_hidden_method_call_asks_and_everyday_text_does_not(command: str, expected: str) -> None:
    assert _result(blast_radius()(_event("PowerShell", command), {})) == expected


@pytest.mark.parametrize(
    ("text", "exact"),
    [
        ("a\r\nb\rc", "a\nb\nc"),
        ("foo @'\nit's\n'@ x", "foo 'it''s' x"),
        ('foo @"\nsay "$x"\n"@', 'foo "say `"$x`""'),
        ("foo a@'b'", "foo a@'b'"),  # a word with a string in it
        ("foo (1)#'\nb", "foo (1) \nb"),
        ("foo a#'b'", "foo a#'b'"),
        ("foo <#'#> b", "foo   b"),
        ('foo --% \'a "b c" | d', "foo  '''a' 'b c'| d"),
        ("foo a,\n b", "foo a,  b"),
        ("a |\nb", "a | b"),
        ("foo `\n b", "foo   b"),
        ("foo a`\nb", "foo a`\nb"),
        ("foo -a`\nb", "foo -a``\nb"),  # no escape in a parameter's name
        ("$h = @{a=foo; b=1}", "$h = @{a=\nfoo; b=1}"),
        ("${a'b}", "${a_b}"),
    ],
)
def test_exact_powershell_writes_each_form_plainly(text: str, exact: str) -> None:
    assert exact_powershell(text) == (exact, [])


def test_exact_powershell_unescapes_line_ends_for_another_shell() -> None:
    assert exact_powershell('"a`nb`u{0a}c"') == ('"a\nb\nc"', [])
    assert exact_powershell('"a`nb"', unescape=False) == ('"a`nb"', [])


def test_expandable_string_ends_where_powershell_ends_it() -> None:
    text = '"$(foo \'"\')""b" c'
    assert expandable_string(text, 1) == ('"$(foo \'"\')""b"', len(text) - 2)
    here = '@"\na\n"@ c'
    assert expandable_string(here, 2, here=True) == ('"\na"', len(here) - 2)


@pytest.mark.parametrize(("text", "end"), [("(a(b)c)d", 6), ("(a(b)", 4), ("(", 0)])
def test_closing_bracket_counts_brackets(text: str, end: int) -> None:
    assert closing_bracket(text, 0) == end


@pytest.mark.parametrize(
    ("tool", "command", "expected"),
    [
        ("PowerShell", "'git push -f' | cmd", "ASK"),
        ("PowerShell", "'git push -f' | & cmd.exe /q", "ASK"),
        ("PowerShell", "'git push -f' | pwsh -NoProfile", "ASK"),
        ("Bash", "echo 'git push -f' | cmd.exe", "ASK"),
        ("Bash", "echo 'git push -f' | powershell", "ASK"),
        ("PowerShell", "'x' | cmd /c more", "ALLOW"),
        ("PowerShell", "'x' | pwsh -NoProfile -c 'foo'", "ALLOW"),
        ("PowerShell", "pwsh -Version", "ALLOW"),
        ("Bash", "ls | grep cmd", "ALLOW"),
    ],
)
def test_text_sent_to_a_windows_shell_asks(tool: str, command: str, expected: str) -> None:
    assert _result(blast_radius()(_event(tool, command), {})) == expected
    assert _result(github_policy()(_event(tool, command))) == expected


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ('cmd //c "git push --force origin main"', "DENY"),
        ("cmd //C git push --force origin main", "DENY"),
        ("cmd //c dir", "ALLOW"),
    ],
)
def test_the_git_bash_spelling_of_cmd_c_is_read(command: str, expected: str) -> None:
    assert _result(_BLAST_DENY(_event("Bash", command), {})) == expected
    assert _result(github_policy()(_event("Bash", command))) == expected


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("gh api repos/o/r $f", "ASK"),
        ("gh api $f", "ASK"),
        ("gh api repos/o/r ${f:-a}", "ASK"),
        ("gh -R o/r api x $f", "ASK"),
        ("gh api repos/o/r -p -- $f", "ASK"),  # ``--`` may be the value of ``-p``
        ("bash -c 'gh api x $f'", "ASK"),
        ("wsl gh api x $f", "ASK"),
        ("sudo gh api x $f", "ASK"),
        # The value is not a literal, or not surely set.
        ("read f; gh api x $f", "ASK"),
        ("f=(a b); gh api x $f", "ASK"),
        ("for f in *.py; do gh api x $f; done", "ASK"),
        ("f={a,-X}; gh api x $f", "ASK"),
        ("x || f=a && gh api x $f", "ASK"),
        ("f=a | gh api x $f", "ASK"),
        ("(f=a); gh api x $f", "ASK"),
        ("if x; then f=a; fi; gh api x $f", "ASK"),
        ("gh api x $f; f=a", "ASK"),
        ("f=a gh api x $f", "ASK"),
        # The value is an option, or names the subcommand.
        ("f=--force; git push $f origin main", "DENY"),
        ("f='push --force'; git $f origin main", "DENY"),
        ("for f in --force; do git push $f origin main; done", "DENY"),
        ("b=main; while x; do git push $b; b='--force origin main'; done", "DENY"),
        ("b=main; g() { git push $b; }; b=--force; g", "DENY"),
        ("a=--for; b=${a}ce; git push $b origin main", "DENY"),
        # An array is as many words as it has.
        ('a=(push --force origin main); git "${a[@]}"', "DENY"),
        ("a=(push\n  --force \"$x\" 'a b'\n); sudo git ${a[*]}", "DENY"),
        ('a=(status); if x; then a=(push -f); fi; git -C d "${a[@]}"', "DENY"),
        ('a=(push origin); a+=(--force); git "${a[@]}"', "DENY"),
        ("bash -c 'a=(push --force); git \"${a[@]}\"'", "DENY"),
        ('gh api "${a[@]}"', "ASK"),
        ('gh api x "$@"', "ASK"),
        ('a=(-F $x); gh api x "${a[@]}"', "ASK"),
        ('a=(repos/o/r --jq .x); gh api "${a[@]}"', "ALLOW"),
        # The value is known and harmless, or cannot be an option.
        ("f=main; gh api $f", "ALLOW"),
        ("x && f=main && gh api $f", "ALLOW"),
        ("for n in 1 2 3\ndo\n  gh api $n\ndone", "ALLOW"),
        ("base=x; range=$base/y; gh api $range", "ALLOW"),
        ("gh api repos/$owner/$repo", "ALLOW"),
        ("gh api -- $f", "ALLOW"),
        ('gh api "$f"', "ALLOW"),
        ("gh api x > $f", "ALLOW"),
        ("ls $x | grep 'gh api'", "ALLOW"),
    ],
)
def test_a_bash_variable_that_may_be_an_option_is_judged(command: str, expected: str) -> None:
    assert _result(_BLAST_DENY(_event("Bash", command), {})) == expected
    assert _result(github_policy()(_event("Bash", command))) == expected


@pytest.mark.parametrize(
    "command",
    [
        "git push $f",
        "git push origin $branch",
        "git -C $dir push origin $branch",
        "c=push; git $c $f",
        "gh pr create --title $title",
        "gh pr comment $n --body x",
        "gh issue close $n",
        "gh workflow run $name",
        f"for n in {' '.join(map(str, range(60)))}; do gh pr close $n; done",
    ],
)
def test_an_unknown_word_of_a_command_that_writes_asks(command: str) -> None:
    assert _result(blast_radius()(_event("Bash", command), {})) == "ASK"


@pytest.mark.parametrize(
    "command",
    [
        "git show $sha",
        "git log $branch..HEAD",
        "git diff $base",
        "git add $files",
        "gh pr view $n",
        "gh api repos/$owner/$repo",
        "rg foo $dir",
        "for f in *.py; do rg foo $f; done",
        "for f in *.py; do git log -1 $f; done",
        "gh pr list | while read n; do gh pr view $n; done",
        "git diff --stat $base $head",
        "git log --oneline -5 $branch -- src",
        "git show $sha:$file",
        "git rev-parse $ref",
        "git merge-base $base HEAD",
        "git rev-list --count $base..$head",
        "git blame -L 10,20 $file",
        "git ls-files $dir",
        "git grep -n $word $sha",
        "git branch --contains $sha",
        "git fetch origin $branch",
        "git cat-file -p $blob",
        "git stash show $entry",
        "git diff --numstat v1.0 $sha -- $file",
        "if git diff --quiet $base; then echo same; fi",
        "while read -r f; do git log -1 --format=%h $f; done < files.txt",
        "gh pr diff $n",
        "gh pr checks $n --watch",
        "gh pr status --repo $repo",
        "gh pr list --state $state",
        "gh run view $id --log-failed",
        "gh run list --branch $branch",
        "gh issue view $n --json title,body",
        "rg -n $pattern src tests",
        "rg -l foo $files | head",
        f"for n in {' '.join(map(str, range(60)))}; do git show HEAD~$n; done",
        "git show $sha; " * 2000,
        'git log "${args[@]}"; git "${args[@]}"; f() { git diff "$@"; }',
        'args=(log --oneline "$ref"); args+=(-- src); git "${args[@]}"',
        'files=(a.py "b c.py"); git diff -- "${files[@]}"; rg foo "${files[@]}"',
        'gh pr view "${args[@]}"; echo "${#args[@]}"',
    ],
    ids=lambda command: command[:60],
)
def test_a_variable_in_a_read_only_command_keeps_its_decision(command: str) -> None:
    assert set(_decisions(command, "Bash").values()) == {"ALLOW"}


@pytest.mark.parametrize(
    "command",
    [
        "git -C $dir status",
        "sha=$(git rev-parse HEAD); git show $sha",
        "d=$(mktemp -d); rg foo $d",
        "for f in $(git diff --name-only); do git log -1 $f; done",
    ],
)
def test_blast_radius_allows_a_read_that_other_policies_stop(command: str) -> None:
    assert _result(blast_radius()(_event("Bash", command), {})) == "ALLOW"


def test_variable_arguments_spells_each_value() -> None:
    command = 'for f in -XDELETE \'a b\'; do gh api x $f "$f" "$g"; done'
    assert variable_arguments(command) == (
        ['gh api x -XDELETE "-XDELETE" "$g"', 'gh api x a b "a b" "$g"'],
        [],
    )
    assert variable_arguments("rg a $f") == ([], [])
    assert variable_arguments("f=-a; rg $f") == (["rg -a"], [])
    assert variable_arguments("sudo; git show $f") == ([], [])
    assert variable_arguments("gh api $f") == ([], ["gh gets arguments from an unquoted $f"])
    many = " ".join(map(str, range(60)))
    too_many = ([], ["git runs with too many different values"])
    assert variable_arguments(f"for n in {many}; do git show $n; done") == ([], [])
    assert variable_arguments(f"for n in {many}; do git push x $n; done") == too_many
    assert variable_arguments(f"for n in {many}; do git $n; done") == too_many
    # A long command is judged without its values.
    assert variable_arguments("f=a; gh api $f; " + "git show $f; " * 2000) == (
        [],
        ["gh gets arguments from an unquoted $f"],
    )


@pytest.mark.parametrize(
    "form",
    [
        "for n in 1 2; do {}; done",
        "for a in 1; do\t{}\ndone",
        "for a in 1; do for b in 2; do {}; done; done",
        "for a in 1; do if x; then {}; fi; done",
        "for a in 1; do {{ {}; }}; done",
        "for a in 1; do ( {} ); done",
        "while {}; do x; done",
        "until {}; do x; done",
        "if {}; then x; fi",
        "if x; then {}; fi",
        "if x; then y; else {}; fi",
        "if x; then y; elif {}; then z; fi",
        "if ! {}; then x; fi",
        "if ! time {}; then x; fi",
        "! {}",
        "time ! {}",
        "time -p {}",
        "coproc {}",
        "coproc {} 2>&1",
        "coproc P {{ {}; }}",
        "if x; then coproc {}; fi",
        "{{ {}; }}",
        "f() {{ if x; then {}; fi; }}; f",
        "function f {{ {}; }}; f",
        "case $x in a) if y; then {}; fi;; *) z;; esac",
        "x=$(y); for a in 1; do {}; done",
        "bash -c 'for a in 1; do {}; done'",
    ],
)
@pytest.mark.parametrize(
    ("run", "policy"),
    [
        ("git push --force", "push"),
        ("git push --force", "dangerous command"),
        ("rm -rf build", "dangerous command"),
        ("cd /etc", "directory"),
        ("git worktree add ../x", "directory"),
        ('pwsh -c "git push --force"', "push"),
        ('cmd //c "git push --force"', "push"),
    ],
)
def test_a_bash_reserved_word_does_not_hide_a_command(form: str, run: str, policy: str) -> None:
    assert _decisions(form.format(run), "Bash")[policy] == "DENY"


@pytest.mark.parametrize(
    "command",
    [
        "for f in a.py b.py; do git log -1 -- $f; done",
        "for f in *.py; do if grep -q x $f; then git diff --stat -- $f; fi; done",
        "for n in 1 2; do gh pr view $n --json title; done",
        "if git diff --quiet; then echo clean; else git status --short; fi",
        "if ! git diff --cached --quiet; then git diff --cached --stat; fi",
        "while read -r f; do wc -l $f; done < list.txt",
        "until curl -sf http://localhost:8000/health; do sleep 1; done",
        "! grep -rn foo src",
        "time uv run pytest tests/a.py -q",
        "time -f %e git status",
        "coproc tail -f out.log",
        "f() { if [ -f $1 ]; then cat $1; fi; }; f a.txt",
        "case $x in a) git status;; *) git log -1;; esac",
        "for f in a b; do pwsh -c 'Get-Content a.txt'; done",
        "for f in *.sh; do bash -n $f || echo bad; done",
        "for d in a b; do find $d -maxdepth 2 -name .git; done",
        "echo do git push --force",
    ],
)
def test_a_read_only_loop_or_condition_is_allowed(command: str) -> None:
    assert set(_decisions(command, "Bash").values()) == {"ALLOW"}


@pytest.mark.parametrize("tool", ["PowerShell", "Bash"])
@pytest.mark.parametrize(
    ("command", "policy", "expected"),
    [
        ('pwsh -c "git push --force" origin', "push", "DENY"),
        ('powershell -Command "git push --force" origin main', "push", "DENY"),
        ('pwsh "git push --force" origin', "push", "DENY"),
        ('pwsh -c "Remove-Item -Recurse -Force" C:/', "dangerous command", "DENY"),
        ('pwsh -c git commit -m "a; git push --force"', "push", "DENY"),
        # The words with their quotes are still read as well.
        ("pwsh -c 'C:/ -r' 'gh pr merge 1 --admin'", "dangerous command", "DENY"),
        ("pwsh -c 'git log' --oneline", "push", "ALLOW"),
        ('pwsh -c Write-Output "a b"', "push", "ALLOW"),
    ],
)
def test_words_behind_the_quoted_text_of_powershell_do_not_hide_it(
    tool: str, command: str, policy: str, expected: str
) -> None:
    assert _decisions(command, tool)[policy] == expected


@pytest.mark.parametrize(
    "hidden", ["wsl git push --force", "cmd /c 'git push --force'", "pwsh -c 'git push --force'"]
)
@pytest.mark.parametrize(
    "inner", ["echo a 'b' \"it's\" '", "echo \"it's", "echo #", "cat <<EOF", "echo $(", "echo \\"]
)
def test_an_open_quote_in_one_command_does_not_hide_a_later_one(inner: str, hidden: str) -> None:
    quoted = inner.replace("'", "'\\''")
    assert _decisions(f"wsl '{quoted}'; {hidden}", "Bash")["push"] == "DENY"


def test_split_command_segments_adds_the_command_behind_reserved_words() -> None:
    command = "if ! x; then time ! git push; else time -p y; fi; do; echo do z; done > f"
    assert split_command_segments(command) == [
        "if ! x",
        "x",
        "then time ! git push",
        "git push",
        "else time -p y",
        "time -p y",
        "fi",
        "do",
        "echo do z",
        "done > f",
    ]
    with pytest.raises(UnsupportedShellSyntax) as error:
        split_command_segments("while x; do git push; done; $(y)")
    assert error.value.completed_segments == ["while x", "x", "do git push", "git push", "done"]


def test_a_negated_reader_of_a_heredoc_still_asks() -> None:
    command = "bash -c '! cat' <<'EOF'\nx\nEOF"
    assert _result(github_policy()(_event("Bash", command))) == "ASK"


_NESTED = ['pwsh -c "git push --force"', 'cmd //c "git push --force"']
_POLICIES_THAT_STOP_A_PUSH = ("push", "dangerous command")


def _stops_a_push(command: str, tool: str) -> bool:
    decisions = _decisions(command, tool)
    return all(decisions[policy] == "DENY" for policy in _POLICIES_THAT_STOP_A_PUSH)


@pytest.mark.parametrize("nested", _NESTED)
@pytest.mark.parametrize(
    "form",
    [
        "{} 2>&1",
        "{} 2>&1 | tail -5",
        "{} > out.txt",
        "{} >out.txt 2>&1",
        "{}>out.txt",
        "{} >> 'a b.txt'",
        "{} 2>/dev/null || true",
        "{} &> out.txt",
        "{} &>> out.txt",
        "{} < in.txt",
        "{} <<< 'x y'",
        "{} > >(tee out.txt)",
        "{} > $(date +%F).log",
        "{} 3>&1 1>&2 2>&3",
        "2>&1 {}",
        "> out.txt {}",
        "for a in 1; do {} 2>&1; done",
        "x=$({} 2>&1)",
        "x=`{} 2>&1`",
        'echo "$({} 2>&1)"',
        "bash -c '{} 2>&1'",
        "{} \\\n  2>&1",
        "cat > f <<'EOF'\nit's\nEOF\n{} 2>&1",
        "echo a # it's\n{} 2>&1",
    ],
)
def test_a_redirection_in_bash_does_not_hide_a_nested_command(form: str, nested: str) -> None:
    assert _stops_a_push(form.format(nested), "Bash")


@pytest.mark.parametrize(
    "command",
    [
        'pwsh 2>&1 -c "git push --force"',
        'pwsh -c 2>&1 "git push --force"',
        'pwsh -NoProfile >out.txt -Command "git push --force" 2>&1',
        'cmd > out.txt //c "git push --force"',
        "wsl bash -c 'pwsh -c \"git push --force\" 2>&1'",
        "pwsh -c \"cmd /c 'git push --force' 2>&1\"",
        "pwsh -c \"pwsh -c 'git push --force' 2>&1\" 2>&1",
        'cmd //c "pwsh -c ""git push --force"" 2>&1"',
    ],
)
def test_a_redirection_between_the_words_does_not_hide_a_nested_command(command: str) -> None:
    assert _stops_a_push(command, "Bash")


@pytest.mark.parametrize(
    "nested",
    [
        "pwsh -c 'git push --force'",
        'cmd /c "git push --force"',
        "bash -c 'git push --force'",
        "& pwsh -c 'git push --force'",
        "$out = pwsh -c 'git push --force'",
    ],
)
@pytest.mark.parametrize(
    "form",
    [
        "{} 2>&1",
        "{} 2>&1 | Select-Object -Last 5",
        "{} *> out.txt",
        "{} *>&1",
        "{} 3>$null",
        "{} >out.txt 2>$null",
        "{}>out.txt",
        "{} >> (Join-Path $a 'b c.txt')",
        "{} > $env:TEMP\\x.txt",
        "{} > ${{env:TEMP}}\\x.txt",
        "if ($a) {{ {} 2>&1 }}",
        "(({} 2>&1) | Out-String).Trim()",
        'Write-Output "$({} 2>&1)"',
    ],
)
def test_a_redirection_in_powershell_does_not_hide_a_nested_command(
    form: str, nested: str
) -> None:
    assert _stops_a_push(form.format(nested), "PowerShell")


@pytest.mark.parametrize("nested", _NESTED)
@pytest.mark.parametrize(
    "form",
    [
        "sudo {}",
        "sudo -u root {}",
        "nohup {} &",
        "timeout 5 {}",
        "timeout -s KILL 5m {} 2>&1",
        "env A=b {}",
        "env -u A {}",
        "A=b {}",
        "A=b C=d nohup {} > out.txt 2>&1 &",
        "time {}",
        "command {}",
        "exec {}",
        "exec -a name {}",
        "nice -n 10 {}",
        "stdbuf -o L {}",
        "setsid {}",
        "sudo env A=b timeout 5 {}",
        "case $x in (a) {};; esac",
        "case $x in a) {} 2>&1;; esac",
        "eval '{}'",
        "eval '{} 2>&1'",
        "eval 'sudo {}'",
    ],
)
def test_a_wrapper_does_not_hide_a_nested_command(form: str, nested: str) -> None:
    assert _stops_a_push(form.format(nested), "Bash")


@pytest.mark.parametrize(
    "command",
    [
        "sh -c 'git push -f''",
        'sh -c "git push -f""',
        "pwsh -c 'git push --force'@'\n\n'@",
        "pwsh -c 'git push --force'@'\n}",
        "pwsh -c 'git push --force'`n'origin'",
        "cmd //c x /c git push -f",
        "bash --% -c 'git push -f'",
        "git --% push '--force' origin main",
        "bash -c 'echo it''s'; git push -f",
        'bash -c "echo ""a"; git push -f',
        'pwsh -c "git push --force"@"\n\n"@',
    ],
)
def test_an_odd_text_with_a_push_in_it_is_refused(command: str) -> None:
    assert _decisions(command, "PowerShell")["push"] == "DENY"


@pytest.mark.parametrize("options", ["-c", "-euo pipefail -c"])
def test_an_odd_quote_in_a_nested_text_does_not_hide_the_next_command(options: str) -> None:
    command = f'bash {options} "echo it\'s"; cmd //c "git push --force"'
    assert _stops_a_push(command, "Bash")


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize("wrapper", ["winpty", "winpty -Xallow-non-tty -Xplain", "winpty --"])
@pytest.mark.parametrize(
    "command",
    [
        "git push --force origin main",
        "gh api -X DELETE repos/o/r",
        "rm -rf /etc",
        "cmd /c rmdir /s /q C:/Users",
        "pwsh -c 'git push --force origin main'",
        "python a.py",
        "git status",
    ],
)
def test_winpty_is_judged_by_the_command_it_runs(wrapper: str, command: str, tool: str) -> None:
    assert _decisions(f"{wrapper} {command}", tool) == _decisions(command, tool)


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("winpty bash <<'EOF'\npwsh -c 'git push --force origin main' 2>&1\nEOF", "DENY"),
        ("winpty -Xplain /usr/bin/bash -s <<'EOF'\nls\nEOF", "ASK"),
        ("bash -c 'winpty cat' <<'EOF'\nls\nEOF", "ASK"),
        ("winpty bash <<'EOF'\ngit push --force origin main\nEOF", "DENY"),
        ("tee docs/winpty.md <<'EOF'\nls\nEOF", "ALLOW"),
    ],
)
def test_winpty_before_a_reader_of_a_heredoc_asks(command: str, expected: str) -> None:
    assert _decisions(command, "Bash")["push"] == expected


@pytest.mark.parametrize(
    ("tool", "command"),
    [
        ("Bash", "rg foo 2>/dev/null"),
        ("Bash", "git log 2>&1 | head"),
        ("Bash", 'pwsh -c "Get-Content a.txt" 2>&1'),
        ("Bash", 'cmd //c "dir" > out.txt'),
        ("Bash", 'A=b pwsh -c "npm test" > out.txt 2>&1'),
        ("Bash", "timeout 60 pwsh -NoProfile -c 'git status' 2>&1 | tail -3"),
        ("Bash", "echo 'pwsh -c \"git push --force\" 2>&1'"),
        ("Bash", "echo a > pwsh; cat < cmd"),
        ("Bash", "rm -f pwsh.log 2>/dev/null"),
        ("PowerShell", "pwsh -c 'Get-Content a.txt' 2>&1"),
        ("PowerShell", "cmd /c dir > out.txt"),
        ("PowerShell", "Get-Command pwsh 2>$null"),
        ("PowerShell", "bash -c 'git log -3' 2>&1 | Select-Object -First 3"),
        ("PowerShell", "'pwsh -c \"git push --force\"' > notes.txt"),
    ],
)
def test_a_redirected_read_keeps_its_decision(tool: str, command: str) -> None:
    assert set(_decisions(command, tool).values()) == {"ALLOW"}


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize(
    "options",
    ["-euo pipefail -c", "-eo pipefail -lc", "-euO extglob -c", "-ceuo pipefail"],
)
@pytest.mark.parametrize(
    ("command", "policy"),
    [
        ("git push --force origin main", "push"),
        ("git push --force origin main", "dangerous command"),
        ("rm -rf /etc", "dangerous command"),
        ("cd D:/other", "directory"),
    ],
)
def test_an_option_name_does_not_hide_the_text_of_a_shell(
    options: str, command: str, policy: str, tool: str
) -> None:
    assert _decisions(f"bash {options} '{command}'", tool)[policy] == "DENY"


@pytest.mark.parametrize(
    "command",
    ["bash -euo pipefail -c 'ls | head'", "bash -euo pipefail a.sh -c 'git push --force'"],
)
def test_a_shell_with_an_option_name_that_runs_no_dangerous_text_is_allowed(command: str) -> None:
    assert _result(gitlab_policy()(_event("PowerShell", command))) == "ASK"
    assert _decisions(command, "Bash")["dangerous command"] == "ALLOW"


@pytest.mark.parametrize(
    ("command", "policy"),
    [
        ("2>/dev/null git push --force origin main", "push"),
        ("git 2>/dev/null push --force origin main", "dangerous command"),
        ("git push 2>&1 --force", "push"),
        ("if 2>/dev/null git push --force; then x; fi", "push"),
        ("2>&1 A=b sudo git push --force", "push"),
        ("x=$(2>/dev/null git push --force)", "dangerous command"),
        ("bash -c '2>/dev/null git push --force'", "push"),
        ("2>/dev/null gh pr merge 1 --admin", "dangerous command"),
        (">/dev/null 2>&1 rm -rf /etc", "dangerous command"),
        (">/dev/null cd D:/other", "directory"),
    ],
)
def test_a_redirection_before_the_last_word_does_not_hide_a_command(
    command: str, policy: str
) -> None:
    assert _decisions(command, "Bash")[policy] == "DENY"


@pytest.mark.parametrize(
    "command",
    [
        "2>/dev/null git log -3",
        "git diff 2>/dev/null --stat | head",
        "> out.txt git status",
        "find . 2>/dev/null -name '*.py'",
        "grep -rn foo 2>/dev/null src",
        "2>/dev/null command -v $tool",
        "[[ $a > $b ]] && echo x; (( a > b )); echo a 2>&1 b",
        "cat <<'EOF' > a.txt\nx\nEOF",
    ],
)
def test_a_redirection_before_the_last_word_of_a_read_is_allowed(command: str) -> None:
    assert set(_decisions(command, "Bash").values()) == {"ALLOW"}


def test_a_nested_shell_does_not_answer_for_a_shell_that_reads_its_input() -> None:
    command = 'a | cmd /c cmd //c "git push"\\ 2>&1'
    assert _decisions(command, "Bash")["directory"] == "ASK"


@pytest.mark.parametrize(
    ("command", "statements"),
    [
        ('a \'b c\' 2>&1 >x "d\\"e"', [["a", "b c", 'd"e']]),
        ("a 2 >x b2>y '3'>z", [["a", "2", "b2", "3"]]),
        ("{fd}>x a &>> y; b >& z", [["a"], ["b"]]),
        ("a \"$(b 'c' >x)\" d", [["b", "c"], ["a", "$(b 'c' >x)", "d"]]),
        ("a `b 2>x`; c > >(d e)", [["b"], ["a", "`b 2>x`"], ["d", "e"], ["c"]]),
        ("a <<'E' 2>&1\nit's\nE\nb # it's\nc#d", [["a"], ["b"], ["c#d"]]),
        ("if ! a; then { b; }; fi", [["a"], ["b"], ["fi"]]),
        (
            "$(case $x in (a) b;; c) d;; esac) e",
            [
                ["case", "$x", "in"],
                ["a"],
                ["b"],
                ["c"],
                ["d"],
                ["esac"],
                ["$(case $x in (a) b;; c) d;; esac)", "e"],
            ],
        ),
        ("a \\\n b", [["a", "b"]]),
        ('a "b', [["a", "b"]]),
    ],
)
def test_bash_statements_leave_out_what_the_command_does_not_get(
    command: str, statements: list[list[str]]
) -> None:
    assert bash_statements(command) == statements


@pytest.mark.parametrize(
    ("powershell", "text", "plain"),
    [
        (True, "a 'b > c' 2>&1 *> x.txt d", "a 'b > c'    d"),
        (True, 'a "$(b ">")" >"x y"; c', 'a "$(b ">")"  ; c'),
        (True, "a > (b (c) 2>x) d", "a   d\n(b (c)  )"),
        (True, "a2>${b c}|d", "a2 |d"),
        (False, "a \"b > c\" 'd > e' ^> f>nul&g", 'a "b > c" \'d   ^> f &g'),
    ],
)
def test_without_redirections_keeps_the_rest_of_the_text(
    powershell: bool, text: str, plain: str
) -> None:
    assert without_redirections(text, powershell=powershell) == plain


def _five_decisions(command: str, tool: str) -> dict[str, str]:
    """The decisions of :data:`_POLICIES` and of the GitHub policy with its defaults."""
    return {
        "github": _result(github_policy()(_event(tool, command))),
        **_decisions(command, tool),
    }


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize(
    "command",
    [
        "git -c alias.p=push p -f origin main",
        "git -c 'alias.p=push -f' p origin main",
        "git --no-pager -c ALIAS.p=push p -f origin main",
        "git --config-env=alias.p=V p -f origin main",
        "git --config-env alias.p=V p -f origin main",
        "git -c alias.x='!rm -rf /' x",
        'bash -c "git -c alias.p=push p -f origin main"',
        'pwsh -c "git -c alias.p=push p -f origin main"',
        "HOME=/tmp/ git -c alias.p=push p -f origin main",
        "env git -c alias.p=push p -f origin main",
    ],
)
def test_a_git_alias_on_the_command_line_asks(tool: str, command: str) -> None:
    assert set(_five_decisions(command, tool).values()) == {"ASK"}


@pytest.mark.parametrize(
    ("tool", "command"),
    [
        (
            "Bash",
            "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.p GIT_CONFIG_VALUE_0=push"
            " git p -f origin main",
        ),
        ("Bash", "GIT_CONFIG_PARAMETERS=\"'a.b=c' 'alias.p=push'\" git p -f origin main"),
        ("Bash", "if ! git -c alias.p=push p -f origin main; then echo x; fi"),
        ("Bash", "G=git; $G -c alias.p=push p -f origin main"),
        ("Bash", "A=alias.p=push; git -c $A p -f origin main"),
        ("Bash", 'A=alias.p=push; git -c "$A" p -f origin main'),
        ("Bash", 'O="-c alias.p=push"; git $O p -f origin main'),
        ("Bash", "env -S 'git -c alias.p=push p -f origin main'"),
        ("Bash", "env -S'git -c alias.p=push p -f origin main'"),
        ("Bash", "env -vS 'git -c alias.p=push p -f origin main'"),
        ("Bash", "GIT_CONFIG_KEY_0=alias.p env -S 'A=b git p -f origin main'"),
        ("Bash", "env.exe git -c alias.p=push p -f origin main"),
        ("Bash", "/usr/bin/env.exe git -c alias.p=push p -f origin main"),
        ("PowerShell", "& git -c alias.p=push p -f origin main"),
        ("PowerShell", "$x = git -c alias.p=push p -f origin main"),
        ("PowerShell", "$a = @('-c','alias.p=push'); git @a p -f origin main"),
        ("shell", ["git", "-c", "alias.p=push", "p", "-f", "origin", "main"]),
        ("shell", ["bash", "-lc", "git -c alias.p=push p -f origin main"]),
    ],
)
def test_a_git_alias_in_the_words_of_one_shell_asks(tool: str, command: str | list[str]) -> None:
    event = {"type": "tool_call", "data": {"name": tool, "arguments": {"command": command}}}
    policies = {"github": github_policy(), **_POLICIES}
    assert {name: _result(policy(event)) for name, policy in policies.items()} == dict.fromkeys(
        policies, "ASK"
    )


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
def test_a_git_alias_does_not_soften_a_refusal(tool: str) -> None:
    push = _five_decisions("git -c alias.p=push push -f origin main", tool)
    assert push == {**dict.fromkeys(push, "DENY"), "directory": "ASK"}
    folder = _five_decisions("git -C . -c ALIAS.p=push p -f origin main", tool)
    assert folder == {**dict.fromkeys(folder, "ASK"), "directory": "DENY"}


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize(
    "command",
    [
        "git config --get alias.p",
        "git config --get-regexp alias",
        "git -c core.quotepath=false status",
        "git -c color.ui=never log -1",
        "git grep -c alias. -- README.md",
        'git log --grep "-c alias.p=push"',
        'git commit -m "x\ngit -c alias.p=push p"',
        "rg -c alias. README.md",
        "git -c user.name=alias.x log -1",
        "git config alias.x status",
        "git switch -c alias.branch",
        "env git -c color.ui=never log -1",
    ],
)
def test_a_git_command_that_defines_no_alias_is_allowed(tool: str, command: str) -> None:
    assert set(_five_decisions(command, tool).values()) == {"ALLOW"}


@pytest.mark.parametrize(
    "command",
    [
        "cat > notes.md <<'EOF'\nfix\n\ngit -c alias.p=push p -f\nEOF",
        "git commit -F - <<'EOF'\nfix\n\ngit -c alias.p=push p -f\nEOF",
        "A=color.ui=never; git -c $A log -1",
        "A=alias.p=push; echo git -c $A p",
    ],
)
def test_bash_text_that_only_names_a_git_alias_is_allowed(command: str) -> None:
    assert set(_five_decisions(command, "Bash").values()) == {"ALLOW"}
