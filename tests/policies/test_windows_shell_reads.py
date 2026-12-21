"""Read-only PowerShell commands are classified instead of asked about.

Verdicts are (working-directory policy, ``blast_radius``, GitHub policy) from the real
handlers, resolved through the fork patch registry.
"""

from __future__ import annotations

import base64

import pytest

from omnigent.policies.windows_shell import analyze_command, normalize_punctuation, separator_index
from omnigent.policies.windows_shell_reads import PLACEHOLDER, mask_read_only_substitutions
from tests.policies.test_windows_shell_policies import (
    _BLAST_ASK,
    _CD,
    _GITHUB,
    _result,
    _shell_call,
)

# PowerShell runs the ``$(Remove-Item ...)``: the quotes in the here-string are text.
_HIDDEN_BY_HERE_STRING = (
    'echo $(git ls-files) @"\n a " b \' $(Remove-Item -Recurse -Force src) \' c "\n"@'
)
# What ``pwsh -EncodedCommand`` takes: base64 of the UTF-16 text.
_ENCODED_FORCE_PUSH = base64.b64encode("git push -f".encode("utf-16-le")).decode()
_ALLOW = ("ALLOW", "ALLOW", "ALLOW")
_REFUSED = ("DENY", "ALLOW", "ASK")  # a bash substitution: the bash policies refuse it
_REFUSED_RG = ("DENY", "ASK", "ASK")  # rg is also asked about an argument it cannot read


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
        "git log -- $(git ls-files | Select-Object -First 3)",
        "git log --format=%H -- $(git diff --name-only)",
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
        ("rg x -- $(Set-Content file text)", _REFUSED_RG),
        ("rg x -- $(rg x -- $(Set-Content file text))", _REFUSED_RG),
        ("rg x -- $(git ls-files > file)", _REFUSED_RG),
        ("rg x -- $(git ls-files) >> file", _REFUSED_RG),
        ("$f = $(git ls-files); rg x $f", ("ASK", "ASK", "ASK")),
        ("iex $(git ls-files)", ("DENY", "ASK", "ASK")),
        ("Invoke-Expression $(git ls-files)", ("DENY", "ASK", "ASK")),
        ("& $(git ls-files)", ("DENY", "ASK", "ASK")),
        ("$f = $(git ls-files); & $f", ("DENY", "ASK", "ASK")),
        ("rg x -- $(git push)", ("DENY", "ASK", "ASK")),
        ("rg x -- $(git -C other ls-files)", _REFUSED_RG),
        ("rg --pre app x -- $(git ls-files)", _REFUSED_RG),
        ("git diff $(git rev-parse HEAD)", ("DENY", "ASK", "ASK")),
        ("cd $(git rev-parse --show-toplevel)", _REFUSED),
        ("git -C $(git rev-parse --show-toplevel) status", ("DENY", "ASK", "ASK")),
        ("Remove-Item $(git ls-files)", ("DENY", "ASK", "ASK")),
        ("git fetch; echo $(git rev-parse HEAD)", _REFUSED),
        ("rg x -- $(git ls-files | ForEach-Object { $_ })", _REFUSED_RG),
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
        ("git log -- $(git ls-files | Select-Object -First 3)", f"git log -- {PLACEHOLDER}"),
        ("Get-Content $(git ls-files -m)", f"Get-Content {PLACEHOLDER}"),
        ("echo $(Get-ChildItem a,b)", f"echo {PLACEHOLDER}"),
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
        "$f = $(git ls-files); & $f",
        "$env:PATH = $(git ls-files)",
        'pwsh -Command "rg x $(git ls-files)"',
        'bash -c "echo $(git ls-files)"',
        # Review findings: a body is a listing of repository paths, never text or objects.
        "$f = $(echo --output=pwned.txt); git log -- $f",
        "echo $(echo --output=pwned.txt)",
        "Get-ChildItem | Sort-Object -Property $(git ls-files)",
        "Get-ChildItem | Select-Object -Property $(git ls-files)",
        "Get-ChildItem | Measure-Object -Property $(git ls-files)",
        "Get-ChildItem | Where-Object $(git ls-files)",
        "echo $(Get-Item 'function:cd..' | Select-Object -ExpandProperty ScriptBlock)",
        "echo $(Get-Item README.md)",
        "echo $(Get-Content README.md)",
        "echo $(git ls-files | Select-Object -ExpandProperty Name)",
        "echo $(Get-ChildItem -Path:..\\x)",
        "echo $(Get-ChildItem -Path:C:\\x)",
        "echo $(Get-ChildItem function:)",
        "echo $(Get-ChildItem env:)",
        "echo $(Get-ChildItem HKCU:\\Software)",
        "echo $(Get-ChildItem cert:\\CurrentUser)",
        "echo $(Get-ChildItem \\\\host\\share)",
        "echo $(Get-ChildItem //host/share)",
        "Get-Content -Path:..\\x $(git ls-files)",
        "Get-Content \\\\host\\share\\x $(git ls-files)",
        "rg x -- $(git ls-files -O/x)",
        "rg x -- $(git ls-files --git-dir=x)",
        "rg x -- $(git log -n 3)",
        "rg x -- $(git show HEAD)",
        "rg x -- $(git diff)",
        "rg -z x -- $(git ls-files)",
        "rg -nz x -- $(git ls-files)",
        "rg --search-zip x -- $(git ls-files)",
        "rg --pre=app x -- $(git ls-files)",
        "rg --hostname-bin app x -- $(git ls-files)",
        "git log -p -- $(git ls-files)",
        "echo “'” $(git ls-files) ; Remove-Item x ; “'”",
        # A here-string's quotes are text; this scan would read them as quotes.
        _HIDDEN_BY_HERE_STRING,
        'rg x -- $(git ls-files) @"\n a " b \' $(git push --force) \' c "\n"@',
        "echo $(git ls-files) @'\nx\n'@",
        # A comma makes an array: every element must stay in the tree.
        "Get-Content a,\\\\host\\share\\x $(git ls-files)",
        "echo $(Get-ChildItem a,..\\x)",
        "echo $(Get-ChildItem –Path:\\\\host\\share)",
        # ``-e`` takes ``--`` as its value, so the substitution is still read as an option.
        "rg -e -- $(git ls-files)",
        "git log --grep -- $(git ls-files)",
        "rg -o -- $(git ls-files)",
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


_ASK_ALL = ("ASK", "ASK", "ASK")
_SCOPES = ["local", "global", "script", "private", "variable", "LOCAL"]


@pytest.mark.parametrize("scope", _SCOPES)
@pytest.mark.parametrize(
    ("template", "os_host", "ps_tool"),
    [
        # A substitution's text becomes an option: ``git log --output=pwned.txt``.
        ("$f = $(echo --output=pwned.txt); git log ${}:f", ("DENY", "ASK", "ASK"), _ASK_ALL),
        ("$f = $(git ls-files); git log ${}:f", _ASK_ALL, _ASK_ALL),
        (
            "$f = $(echo --pre=whoami.exe); rg hello ${}:f probe.txt",
            ("DENY", "ASK", "ASK"),
            _ASK_ALL,
        ),
    ],
)
def test_scoped_variable_references_are_not_data(
    scope: str, template: str, os_host: tuple[str, str, str], ps_tool: tuple[str, str, str]
) -> None:
    command = template.replace("${}", f"${scope}")
    assert _verdicts("sys_os_shell", command, powershell_host=True) == os_host
    assert _verdicts("PowerShell", command, powershell_host=False) == ps_tool


@pytest.mark.parametrize(
    ("command", "os_host", "ps_tool"),
    [
        (
            "Get-ChildItem | Sort-Object -Property $(Get-Item 'function:cd..'"
            " | Select-Object -ExpandProperty ScriptBlock)",
            ("DENY", "ASK", "ASK"),
            _ASK_ALL,
        ),
        ("Get-ChildItem | Select-Object -Property $(git ls-files)", _REFUSED, None),
        ("Get-Content -Path:..\\x $(git ls-files)", _REFUSED, None),
        ("echo $(Get-ChildItem -Path:..\\x)", _REFUSED, None),
        ("echo $(Get-ChildItem -Path:C:\\x)", _REFUSED, None),
        ("echo $(Get-ChildItem function:)", _REFUSED, None),
        ("echo $(Get-ChildItem env:)", _REFUSED, None),
        ("echo $(Get-ChildItem HKCU:\\Software)", _REFUSED, None),
        ("rg x -- $(Get-ChildItem \\\\host\\share)", ("DENY", "ASK", "ASK"), _ASK_ALL),
        ("rg x -- $(git ls-files -O/x)", ("DENY", "ASK", "ASK"), _ASK_ALL),
        ("rg -z x -- $(git ls-files)", ("DENY", "ASK", "ASK"), _ASK_ALL),
        ("rg -nz x -- $(git ls-files)", ("DENY", "ASK", "ASK"), _ASK_ALL),
        ("rg --search-zip x -- $(git ls-files)", ("DENY", "ASK", "ASK"), _ASK_ALL),
        ("rg --pre=app x -- $(git ls-files)", ("DENY", "ASK", "ASK"), _ASK_ALL),
    ],
)
def test_review_bypasses_stay_refused(
    command: str, os_host: tuple[str, str, str], ps_tool: tuple[str, str, str] | None
) -> None:
    assert _verdicts("sys_os_shell", command, powershell_host=True) == os_host
    if ps_tool is not None:  # the other rows were never asked about on the PowerShell tool
        assert _verdicts("PowerShell", command, powershell_host=False) == ps_tool


@pytest.mark.parametrize("tool", ["PowerShell", "sys_os_shell", "Bash"])
@pytest.mark.parametrize(
    "command",
    [
        "echo “'” ; Remove-Item -Recurse -Force src ; “'”",
        'echo ‘"’ ; Remove-Item -Recurse -Force src ; ‘"’',
        "echo „x” ; Remove-Item -Recurse -Force src",
    ],
)
def test_typographic_quotes_are_quotes_like_in_powershell(tool: str, command: str) -> None:
    event = _shell_call(tool, command, powershell_host=tool == "sys_os_shell")
    assert _result(_BLAST_ASK(event, {})) == "ASK"


@pytest.mark.parametrize("tool", ["PowerShell", "sys_os_shell", "Bash"])
@pytest.mark.parametrize(
    "command",
    ["git reset --hard @{u}", "git reset --hard HEAD@{1}", "git reset @{upstream} --hard"],
)
def test_hard_reset_to_a_reflog_or_upstream_revision_is_asked(tool: str, command: str) -> None:
    event = _shell_call(tool, command, powershell_host=tool == "sys_os_shell")
    assert _result(_BLAST_ASK(event, {})) == "ASK"


@pytest.mark.parametrize(
    ("command", "asks"),
    [
        ("git log $f", True),
        ("git log $local:f", True),
        ("git log ${env:X}", True),
        ('git log "msg $f"', True),
        ("rg x $env:X probe.txt", True),
        ("Write-Output --output=x -OutVariable f; git log $f", True),
        ("git log -- $f", False),
        ("git log '$f'", False),
        ("$f = 'main'; git log $f", False),
        ("$f = 'main'; git log $local:f", True),
        # An option that takes a value consumes the ``--``: ``$f`` is still read as an option.
        ("rg -e -- $f", True),
        ("rg -ne -- $f", True),
        ("rg --glob -- $f", True),
        ("rg -o -- $f", True),
        ("git log --grep -- $f", True),
        ("git log --author -- $f", True),
        ("git log -n -- $f", True),
        ("rg -e -- -- $f", False),
        ("rg -i -- $f", False),
        ("rg x -- $f", False),
    ],
)
def test_unknown_variables_in_native_arguments_ask_before_the_option_separator(
    command: str, asks: bool
) -> None:
    assert bool(analyze_command(command, powershell=True).unanalysable) == asks


@pytest.mark.parametrize(
    ("arguments", "index"),
    [
        (["x", "--", "$f"], 1),
        (["-e", "--", "$f"], 3),
        (["-e", "--", "--", "$f"], 2),
        (["--grep", "--", "$f"], 3),
        (["--grep=x", "--", "$f"], 1),
        (["-i", "--", "$f"], 1),
        (["--", "--"], 0),
        ([], 0),
    ],
)
def test_the_option_separator_is_not_the_value_of_an_option(
    arguments: list[str], index: int
) -> None:
    assert separator_index(arguments) == index


def _all_tools(command: str) -> list[tuple[str, tuple[str, str, str]]]:
    return [
        (tool, _verdicts(tool, command, powershell_host=tool == "sys_os_shell"))
        for tool in ("PowerShell", "sys_os_shell", "Bash")
    ]


@pytest.mark.parametrize(
    ("command", "policy", "refused"),
    [
        # Quotes inside the here-string are text, so PowerShell runs the ``$( )`` that follows.
        (_HIDDEN_BY_HERE_STRING, 1, {"ASK", "DENY"}),
        (
            'rg x -- $(git ls-files) @"\n a " b \' $(git push --force) \' c "\n"@',
            1,
            {"DENY"},
        ),
        ('$x = @"\n$(Set-Location ..)\n"@', 0, {"DENY"}),
        # The scan for literals must not lose its place at the quotes inside the here-string.
        ("$d = '..'; Write-Output @\"\n a \" b ' $(Set-Location $d) ' c \"\n\"@", 0, {"DENY"}),
        ("$d = '..'; Write-Output @'\n a ' b \" c '\n'@; Set-Location $d", 0, {"DENY"}),
        ('Write-Output @"\n a " b \' $(Set-Location ..) \' c "\n"@', 0, {"DENY"}),
        ('Write-Output @"\n$(Set-Location ..)\n"@', 0, {"DENY"}),
        ('$x = @"\n$(git push --force)\n"@', 1, {"DENY"}),
        ('$x = @"\n$(git push --force)\n"@', 2, {"DENY"}),
        ("git commit -m @\"\nmessage ' $(git push --force) '\n\"@", 1, {"DENY"}),
        ('Write-Output @"\n\n"@ $(Remove-Item -Recurse -Force src)', 1, {"ASK", "DENY"}),
    ],
)
def test_a_here_string_does_not_hide_a_substitution(
    command: str, policy: int, refused: set[str]
) -> None:
    for tool, verdicts in _all_tools(command):
        assert verdicts[policy] in refused, (tool, verdicts)


@pytest.mark.parametrize(
    "command",
    [
        "Write-Output @'\n$(Set-Location ..)\n'@",
        "Write-Output @'\n a ' b \" $(git push --force) \" c '\n'@",
        'git log --oneline | Write-Output @"\nplain text\n"@',
        'Write-Output @"\n`$(Set-Location ..)\n"@ | Out-Null',
    ],
)
def test_a_here_string_is_still_text_when_it_runs_nothing(command: str) -> None:
    analysis = analyze_command(command, powershell=True)
    assert [c for c in analysis.commands if c.startswith(("cd", "git push", "Set-"))] == []


def test_a_here_string_substitution_is_analysed_in_the_powershell_text() -> None:
    command = 'Write-Output @"\n a " b \' $(git push --force) \' c "\n"@'
    assert "git push --force" in analyze_command(command, powershell=True).commands


@pytest.mark.parametrize("dash", ["\u2013", "\u2014", "\u2015"])
@pytest.mark.parametrize(
    ("template", "policy", "refused"),
    [
        ("Remove-Item {d}Recurse {d}Force src", 1, {"ASK", "DENY"}),
        ('pwsh {d}Command "git push -f"', 1, {"DENY"}),
        ('pwsh {d}Command "git push -f"', 2, {"DENY"}),
        ("pwsh {d}EncodedCommand " + _ENCODED_FORCE_PUSH, 1, {"DENY"}),
        ("pwsh {d}EncodedCommand " + _ENCODED_FORCE_PUSH, 2, {"DENY"}),
        ('pwsh {d}Command "Set-Location .."', 0, {"DENY"}),
    ],
)
def test_en_and_em_dashes_start_parameters_like_a_hyphen(
    dash: str, template: str, policy: int, refused: set[str]
) -> None:
    command = template.replace("{d}", dash)
    for tool, verdicts in _all_tools(command):
        assert verdicts[policy] in refused, (tool, verdicts)


def test_dashes_and_quotes_are_spelled_like_powershell_reads_them() -> None:
    assert normalize_punctuation("a\u2013b\u2014c\u2015d \u2018x\u2019 \u201cy\u201d") == (
        "a-b-c-d 'x' \"y\""
    )


@pytest.mark.parametrize(
    "command",
    [
        "Get-Content a,\\\\host\\share\\x $(git ls-files)",
        "echo $(Get-ChildItem a,..\\x)",
        "echo $(Get-ChildItem –Path:\\\\host\\share)",
        "echo $(Get-ChildItem –Path:a,..\\x)",
        "rg x -- $(Get-ChildItem a,C:\\x)",
    ],
)
def test_comma_arrays_and_dash_parameters_keep_the_path_rules(command: str) -> None:
    assert mask_read_only_substitutions(command) == command
    # On the PowerShell host the bash policies keep refusing the substitution, as for Bash.
    assert _verdicts("sys_os_shell", command, powershell_host=True)[0] == "DENY"
    assert _verdicts("Bash", command, powershell_host=False)[0] == "DENY"


@pytest.mark.parametrize(
    "command",
    ["rg -e -- $f", "git log --grep -- $f", "rg -o -- $f", "rg -ne -- $f"],
)
def test_an_option_value_does_not_make_a_variable_data(command: str) -> None:
    assert _verdicts("sys_os_shell", command, powershell_host=True) == _ASK_ALL
    assert _verdicts("PowerShell", command, powershell_host=False) == _ASK_ALL
    # The Bash tool has no ``$f`` to read in an option position: unchanged.
    assert _verdicts("Bash", command, powershell_host=False) == _ALLOW
