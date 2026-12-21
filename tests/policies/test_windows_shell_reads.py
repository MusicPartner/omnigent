"""Read-only PowerShell commands are classified instead of asked about.

Verdicts are (working-directory policy, ``blast_radius``, GitHub policy) from the real
handlers, resolved through the fork patch registry.
"""

from __future__ import annotations

import pytest

from omnigent.policies.windows_shell import analyze_command
from omnigent.policies.windows_shell_reads import PLACEHOLDER, mask_read_only_substitutions
from tests.policies.test_windows_shell_policies import (
    _BLAST_ASK,
    _CD,
    _GITHUB,
    _result,
    _shell_call,
)

_ALLOW = ("ALLOW", "ALLOW", "ALLOW")
_REFUSED = ("DENY", "ALLOW", "ASK")  # a bash substitution: the bash policies refuse it


def _verdicts(tool: str, command: str, *, powershell_host: bool) -> tuple[str, str, str]:
    event = _shell_call(tool, command, powershell_host=powershell_host)
    return _result(_CD(event)), _result(_BLAST_ASK(event, {})), _result(_GITHUB(event))


@pytest.mark.parametrize(
    "command",
    [
        "rg -n foo -- $(git ls-files)",
        "git ls-files -- $(Get-ChildItem -Name)",
        "$f = $(git ls-files '*.py'); rg -n foo -- $f",
        "Get-Content $(Get-ChildItem -Name | Select-Object -First 1)",
        "echo $(git rev-parse HEAD)",
        "rg x -- $(git log --format='%H %s' -n 3)",
        "git log @{u}..HEAD",
        "git rev-parse @{upstream}",
        "git log HEAD@{1}",
        "$files = @(\n  'a.py'\n  'b.py'\n)\ngit diff -- @files",
    ],
)
def test_read_only_commands_are_allowed(command: str) -> None:
    assert _verdicts("sys_os_shell", command, powershell_host=True) == _ALLOW


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("rg x -- $(Set-Content file text)", _REFUSED),
        ("rg x -- $(rg x -- $(Set-Content file text))", _REFUSED),
        ("rg x -- $(git ls-files > file)", _REFUSED),
        ("rg x -- $(git ls-files) >> file", _REFUSED),
        ("iex $(git ls-files)", ("DENY", "ASK", "ASK")),
        ("Invoke-Expression $(git ls-files)", ("DENY", "ASK", "ASK")),
        ("& $(git ls-files)", ("DENY", "ASK", "ASK")),
        ("$f = $(git ls-files); & $f", ("DENY", "ASK", "ASK")),
        ("rg x -- $(git push)", ("DENY", "ASK", "ASK")),
        ("rg x -- $(git -C other ls-files)", _REFUSED),
        ("rg --pre app x -- $(git ls-files)", _REFUSED),
        ("git diff $(git rev-parse HEAD)", ("DENY", "ASK", "ASK")),
        ("cd $(git rev-parse --show-toplevel)", _REFUSED),
        ("git -C $(git rev-parse --show-toplevel) status", ("DENY", "ASK", "ASK")),
        ("Remove-Item $(git ls-files)", ("DENY", "ASK", "ASK")),
        ("git fetch; echo $(git rev-parse HEAD)", _REFUSED),
        ("rg x -- $(git ls-files | ForEach-Object { $_ })", _REFUSED),
        ("git push @{u}", ("ALLOW", "ASK", "ASK")),
        ("git diff @{a=1}", ("ASK", "ASK", "ASK")),
        ("git status && cd ..", ("DENY", "ALLOW", "ALLOW")),
    ],
)
def test_anything_not_provably_read_only_keeps_its_verdict(
    command: str, expected: tuple[str, str, str]
) -> None:
    assert _verdicts("sys_os_shell", command, powershell_host=True) == expected


@pytest.mark.parametrize(
    "command",
    [
        "git ls-files -- $(Get-ChildItem -Name)",
        "git log @{u}..HEAD",
        "$files = @(\n  'a.py'\n  'b.py'\n)\ngit diff -- @files",
    ],
)
def test_the_powershell_tool_allows_the_same_commands(command: str) -> None:
    assert _verdicts("PowerShell", command, powershell_host=False) == _ALLOW


@pytest.mark.parametrize(
    ("tool", "powershell_host"),
    [("Bash", False), ("sys_os_shell", False)],
    ids=["Bash", "os-shell"],
)
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("rg -n foo -- $(git ls-files)", _REFUSED),
        ("$f = $(git ls-files); rg -n foo -- $f", _REFUSED),
        ("echo $(git rev-parse HEAD)", _REFUSED),
        ("rg x -- $(Set-Content file text)", _REFUSED),
        ("git log @{u}..HEAD", _ALLOW),
    ],
)
def test_bash_and_unrecorded_hosts_keep_the_substitution_refusal(
    tool: str, powershell_host: bool, command: str, expected: tuple[str, str, str]
) -> None:
    assert _verdicts(tool, command, powershell_host=powershell_host) == expected


@pytest.mark.parametrize(
    ("command", "masked"),
    [
        ("rg -n foo -- $(git ls-files)", f"rg -n foo -- {PLACEHOLDER}"),
        ("rg -n 'a;b' -- $(Get-ChildItem -Name)", f"rg -n 'a;b' -- {PLACEHOLDER}"),
        ('echo "files: $(git ls-files)"', f'echo "files: {PLACEHOLDER}"'),
        ("echo '$(git rm x)'", "echo '$(git rm x)'"),
        ("$f=$(git ls-files); rg x -- $f", f"$f={PLACEHOLDER}; rg x -- $f"),
        ("git log -- $(git ls-files | rg py)", f"git log -- {PLACEHOLDER}"),
        ("git status", "git status"),
    ],
)
def test_mask_replaces_read_only_substitutions(command: str, masked: str) -> None:
    assert mask_read_only_substitutions(command) == masked


@pytest.mark.parametrize(
    "command",
    [
        "rg x -- $(Set-Content file text)",
        "rg x -- $(git ls-files > file)",
        "rg x -- $(git ls-files; git status)",
        "rg x -- $(git ls-files && git status)",
        "rg x -- $(git ls-files $(git status))",
        "rg x -- $(git ls-files | ForEach-Object { $_ })",
        "rg x -- $(git ls-files ../other)",
        "rg x -- $(Get-Content C:\\secret)",
        "rg x -- $(git -C other ls-files)",
        "rg x -- $(git push)",
        "rg x -- $(git branch -D x)",
        "rg x -- $(git diff --output=out.txt)",
        "rg x -- $(git ls-files --recurse-submodules)",
        "rg x -- $(git ls-files",
        "rg x -- $()",
        "rg x -- $(git ls-files `n)",
        "rg x -- $($path)",
        "rg x -- $(git ls-files) >> file",
        "rg x -- $(git ls-files) | Set-Content out.txt",
        "rg --pre app x -- $(git ls-files)",
        "rg x $(git ls-files)",
        "rg x -$(git ls-files)",
        "git diff $(git rev-parse HEAD)",
        "git push origin $(git branch --show-current)",
        "cd $(git rev-parse --show-toplevel)",
        "Remove-Item $(git ls-files)",
        "git fetch; echo $(git rev-parse HEAD)",
        "iex $(git ls-files)",
        "& $(git ls-files)",
        ". $(git ls-files)",
        "$f = $(git ls-files); rg x $f",
        "$f = $(git ls-files); & $f",
        "$env:PATH = $(git ls-files)",
        'pwsh -Command "rg x $(git ls-files)"',
        'bash -c "echo $(git ls-files)"',
    ],
)
def test_mask_leaves_everything_else_alone(command: str) -> None:
    assert mask_read_only_substitutions(command) == command


@pytest.mark.parametrize(
    ("command", "statements", "unanalysable"),
    [
        ("git log @{u}..HEAD", ["git log '@{u}..HEAD'"], []),
        ("git rev-parse @{upstream}", ["git rev-parse '@{upstream}'"], []),
        ("git log HEAD@{1}", ["git log 'HEAD@{1}'"], []),
        ("git diff @{a=1}", ["git diff @", "a=1"], ["git gets arguments from @"]),
        (
            "$files = @(\n  'a.py'\n  'b.py'\n)\ngit diff -- @files",
            ["git diff -- a.py b.py"],
            [],
        ),
        (
            "$files = @(\n  'a.py'\n  $b\n)\ngit diff -- @files",
            ["a.py", "git diff -- @files"],
            ["git gets arguments from @files"],
        ),
    ],
)
def test_revisions_and_literal_arrays_are_read(
    command: str, statements: list[str], unanalysable: list[str]
) -> None:
    analysis = analyze_command(command, powershell=True)
    assert (analysis.commands, analysis.unanalysable) == (statements, unanalysable)
