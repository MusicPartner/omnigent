"""Built-in shell policies applied to PowerShell, cmd, Windows wrappers and apply_patch.

Calls the real handlers, resolved through the fork patch registry, with events
shaped like the policy engine delivers them. Platform-neutral on purpose: the
server that evaluates policies may be Linux.
"""

from __future__ import annotations

import base64
import importlib
import shlex
from typing import Any

import pytest

from omnigent._fork import patches
from omnigent.policies import windows_host_dialect
from omnigent.policies.builtins.github import github_policy
from omnigent.policies.builtins.gitlab import gitlab_policy
from omnigent.policies.builtins.orchestration import blast_radius, read_only_os, worktree_guard
from omnigent.policies.builtins.safety import ask_on_os_tools
from omnigent.policies.builtins.tool_allowlist import allow_only_tools
from omnigent.policies.builtins.working_dir import block_working_dir_changes
from omnigent.policies.windows_shell import analyze_command, to_posix_path

patches.install()

_POLICY_PATCHES = [
    patch
    for patch in patches.PATCHES
    if patch.factory.__module__ == "omnigent._fork.windows_policies"
]


def _event(tool: str, **arguments: Any) -> dict[str, Any]:  # type: ignore[explicit-any]
    return {"type": "tool_call", "data": {"name": tool, "arguments": arguments}}


def _result(verdict: dict[str, Any] | None) -> str:  # type: ignore[explicit-any]
    return "ALLOW" if verdict is None else verdict["result"]


def _encoded(command: str) -> str:
    return base64.b64encode(command.encode("utf-16-le")).decode("ascii")


def _patch(*lines: str) -> str:
    return "\n".join(["*** Begin Patch", *lines, "*** End Patch"])


_BLAST_DENY = blast_radius(risky_action="DENY")
_BLAST_ASK = blast_radius()


def _blast(evaluate: Any, tool: str, command: Any) -> str:  # type: ignore[explicit-any]
    return _result(evaluate(_event(tool, command=command), {}))


def test_policy_patches_are_registered_and_installed() -> None:
    assert {patch.attr for patch in _POLICY_PATCHES} == {
        "_FILE_AND_SHELL_TOOLS",
        "blast_radius",
        "worktree_guard",
        "read_only_os",
        "block_working_dir_changes",
        "azure_devops_policy",
        "github_policy",
        "gitlab_policy",
        "ask_on_os_tools",
        "cel_policy",
        "risk_score_policy",
    }
    for patch in _POLICY_PATCHES:
        if patch.fingerprint is not None:  # not the fork's own policy, nor a set of names
            assert patch.fingerprint == patches.fingerprint(patches.original_of(patch))
        current = getattr(importlib.import_module(patch.module), patch.attr)
        assert not callable(current) or hasattr(current, patches._ORIGINAL_ATTR)


@pytest.mark.parametrize(
    ("tool", "command", "deny_config", "ask_config"),
    [
        ("PowerShell", "rm -rf /etc", "DENY", "DENY"),
        ("PowerShell", "Remove-Item -Recurse -Force C:\\Windows", "DENY", "DENY"),
        ("PowerShell", "Remove-Item -Recurse -Force C:\\Windows\\System32", "DENY", "DENY"),
        ("PowerShell", "Remove-Item -Recurse -Force 'C:\\Program Files\\x'", "DENY", "DENY"),
        ("PowerShell", "Remove-Item -Recurse -Force C:\\", "DENY", "DENY"),
        ("PowerShell", "Remove-Item -Recurse -Force $env:USERPROFILE", "DENY", "DENY"),
        ("PowerShell", "Remove-Item -Recurse -Force %USERPROFILE%", "DENY", "DENY"),
        ("PowerShell", "rm -r -fo /mnt/c", "DENY", "DENY"),
        ("PowerShell", "Remove-Item -Recurse -Force C:\\work\\x", "DENY", "ASK"),
        ("PowerShell", "Remove-Item -Path C:\\work\\x -Recurse", "DENY", "ASK"),
        ("PowerShell", "ri x -r", "DENY", "ASK"),
        ("PowerShell", "rd /s /q x", "DENY", "ASK"),
        ("PowerShell", "del /s /q x", "DENY", "ASK"),
        ("PowerShell", "rd /s /q C:\\", "DENY", "DENY"),
        ("PowerShell", "Format-Volume -DriveLetter D", "DENY", "DENY"),
        ("PowerShell", "format C: /q", "DENY", "DENY"),
        ("PowerShell", "Clear-Disk -Number 1 -RemoveData", "DENY", "DENY"),
        ("PowerShell", 'cmd /c "rd /s /q x"', "DENY", "ASK"),
        ("PowerShell", 'cmd.exe /c "rd /s /q C:\\"', "DENY", "DENY"),
        ("PowerShell", 'powershell -c "Remove-Item -Recurse x"', "DENY", "ASK"),
        (
            "PowerShell",
            f"pwsh -EncodedCommand {_encoded('Remove-Item -Recurse x')}",
            "DENY",
            "ASK",
        ),
        ("PowerShell", "wsl -e rm -rf x", "DENY", "ASK"),
        ("PowerShell", "bash.exe -c 'rm -rf /etc'", "DENY", "DENY"),
        ("PowerShell", "iex 'x'", "ASK", "ASK"),
        ("PowerShell", "pwsh -EncodedCommand !!notbase64", "ASK", "ASK"),
        ("PowerShell", "[Environment]::CurrentDirectory = 'D:\\'", "ASK", "ASK"),
        ("PowerShell", "echo hi & git push --force", "DENY", "DENY"),
        ("PowerShell", "git.exe push --force", "DENY", "DENY"),
        ("PowerShell", "Get-ChildItem x | Remove-Item -Recurse", "DENY", "ASK"),
        ("PowerShell", "gci C:\\work\\x -Recurse | ri -Force", "DENY", "ASK"),
        ("PowerShell", "Get-ChildItem C:\\Windows | Remove-Item -Recurse -Force", "DENY", "DENY"),
        ("PowerShell", "Get-Content list.txt | Remove-Item -Recurse", "DENY", "ASK"),
        ("PowerShell", "Get-Content list.txt | Remove-Item", "ASK", "ASK"),
        ("PowerShell", "Test-Path x || Remove-Item -Recurse x", "DENY", "ASK"),
        ("PowerShell", "Get-ChildItem x | Select-Object -First 1", "ALLOW", "ALLOW"),
        ("PowerShell", "Get-ChildItem x | Remove-Item", "ALLOW", "ALLOW"),
        ("PowerShell", ". Remove-Item -Recurse -Force C:\\Windows", "DENY", "DENY"),
        ("PowerShell", "<# x #> Remove-Item -Recurse -Force C:\\Windows", "DENY", "DENY"),
        ("PowerShell", "Remove-Item -Recurse:$true -Force C:\\Windows", "DENY", "DENY"),
        ("PowerShell", "Remove-Item -Path:C:\\Windows -Recurse", "DENY", "DENY"),
        ("PowerShell", "Remove-Item -Recurse:$false C:\\work\\x", "ALLOW", "ALLOW"),
        (
            "PowerShell",
            "Get-ChildItem C:\\Windows -Recurse | ForEach-Object { Remove-Item $_ -Force }",
            "ASK",
            "ASK",
        ),
        ("PowerShell", "git status # Remove-Item -Recurse C:\\Windows", "ALLOW", "ALLOW"),
        ("PowerShell", "echo '<# not a comment #>'", "ALLOW", "ALLOW"),
        ("PowerShell", "Remove-Item x", "ALLOW", "ALLOW"),
        ("PowerShell", "Get-ChildItem C:\\Windows", "ALLOW", "ALLOW"),
        ("PowerShell", "git status", "ALLOW", "ALLOW"),
        ("Bash", "rm -rf /work/x", "DENY", "ASK"),
        ("Bash", "rm -rf /etc", "DENY", "DENY"),
        ("Bash", "git push origin main", "DENY", "ASK"),
        ("Bash", "echo hi", "ALLOW", "ALLOW"),
    ],
)
def test_blast_radius_windows_forms(
    tool: str, command: str, deny_config: str, ask_config: str
) -> None:
    assert _blast(_BLAST_DENY, tool, command) == deny_config
    assert _blast(_BLAST_ASK, tool, command) == ask_config


def test_blast_radius_matches_the_posix_verdict_for_windows_spellings() -> None:
    posix = _blast(_BLAST_ASK, "Bash", "rm -rf /work/x")
    assert posix == "ASK"
    for command in (
        "Remove-Item -Recurse -Force C:\\work\\x",
        "ri C:\\work\\x -r",
        "rd /s /q C:\\work\\x",
    ):
        assert _blast(_BLAST_ASK, "PowerShell", command) == posix


@pytest.mark.parametrize(
    "command",
    [
        ["pwsh", "-Command", "Remove-Item -Recurse -Force x"],
        ["powershell.exe", "-NoProfile", "-Command", "Remove-Item -Recurse -Force x"],
        ["cmd.exe", "/c", "rd /s /q x"],
        "Remove-Item -Recurse -Force x",
    ],
)
@pytest.mark.parametrize("tool", ["shell", "shell_command", "exec_command", "local_shell"])
def test_blast_radius_codex_shell_shapes_match_rm_rf(tool: str, command: Any) -> None:  # type: ignore[explicit-any]
    assert _blast(_BLAST_ASK, tool, command) == _blast(_BLAST_ASK, "Bash", "rm -rf x") == "ASK"
    assert _blast(_BLAST_DENY, tool, command) == "DENY"


def test_blast_radius_codex_exec_command_uses_the_cmd_key() -> None:
    event = _event("exec_command", cmd="Remove-Item -Recurse -Force x")
    assert _result(_BLAST_ASK(event, {})) == "ASK"


def test_blast_radius_disk_deny_uses_the_configured_reason() -> None:
    evaluate = blast_radius(deny_reason="no disks")
    verdict = evaluate(_event("PowerShell", command="Clear-Disk -Number 1"), {})
    assert verdict["result"] == "DENY"
    assert verdict["reason"].startswith("no disks")


_GITHUB = github_policy(write_repos=[])


@pytest.mark.parametrize(
    "command",
    [
        "git.exe push -f",
        "GIT push -f",
        '& "C:\\Program Files\\Git\\cmd\\git.exe" push -f',
        '"C:\\Program Files\\Git\\cmd\\git.exe" push -f',
        "cmd /c git push -f",
        'powershell -c "git push -f"',
        "&{git push -f}",
        'echo "C:\\a\\" ; git push -f ; echo "C:\\b\\"',
        "echo hi & git push -f",
        "gh.exe repo delete o/r --yes",
        f"pwsh -EncodedCommand {_encoded('git push -f')}",
        "wsl git push -f",
    ],
)
def test_github_policy_denies_windows_forms(command: str) -> None:
    assert _result(_GITHUB(_event("PowerShell", command=command))) == "DENY"


def test_github_policy_asks_for_unanalysable_commands_and_allows_reads() -> None:
    assert _result(_GITHUB(_event("PowerShell", command="iex $payload"))) == "ASK"
    assert _result(_GITHUB(_event("PowerShell", command="git.exe status"))) == "ALLOW"
    assert _result(_GITHUB(_event("PowerShell", command="Get-Date"))) == "ALLOW"


def test_github_policy_honours_a_configured_shell_tool_list() -> None:
    evaluate = github_policy(write_repos=[], shell_tools=["terminal"])
    assert _result(evaluate(_event("PowerShell", command="git.exe push -f"))) == "ALLOW"
    assert _result(evaluate(_event("terminal", command="git push -f"))) == "DENY"


def test_gitlab_policy_denies_windows_git_forms() -> None:
    evaluate = gitlab_policy()
    assert _result(evaluate(_event("PowerShell", command="git.exe push -f"))) == "DENY"
    assert _result(evaluate(_event("PowerShell", command="iex $payload"))) == "ASK"


_CD = block_working_dir_changes()


@pytest.mark.parametrize(
    "command",
    [
        "Set-Location D:\\",
        "sl D:\\",
        "Push-Location D:\\",
        "CD D:\\",
        "PUSHD D:\\",
        "chdir D:\\x",
        "cd..",
        "cd\\",
        "git.exe -C D:\\o status",
        'cmd /c "cd /d D:\\ && dir"',
        "Set-Location -LiteralPath 'D:\\x'",
        "echo hi & cd ..",
    ],
)
def test_working_dir_policy_denies_windows_directory_changes(command: str) -> None:
    assert _result(_CD(_event("PowerShell", command=command))) == "DENY"


@pytest.mark.parametrize(
    "command",
    [
        "pwsh -WorkingDirectory D:\\ -Command ls",
        "[System.IO.Directory]::SetCurrentDirectory('D:\\')",
        "wsl --cd /etc ls",
    ],
)
def test_working_dir_policy_asks_when_the_directory_change_is_opaque(command: str) -> None:
    assert _result(_CD(_event("PowerShell", command=command))) == "ASK"


def test_working_dir_policy_keeps_allowed_dirs_and_posix_verdicts() -> None:
    evaluate = block_working_dir_changes(allowed_dirs=["/workspace"])
    quoted = _event("PowerShell", command='Set-Location "/workspace/src"')
    assert _result(evaluate(quoted)) == "ALLOW"
    assert _result(evaluate(_event("PowerShell", command="Set-Location D:\\"))) == "DENY"
    assert _result(evaluate(_event("Bash", command="cd /workspace/src"))) == "ALLOW"
    assert _result(evaluate(_event("Bash", command="cd /etc"))) == "DENY"
    assert _result(_CD(_event("PowerShell", command="Get-ChildItem"))) == "ALLOW"


def test_ask_on_os_tools_covers_powershell_shells() -> None:
    for tool in (
        "PowerShell",
        "powershell",
        "pwsh",
        "shell_command",
        "exec_command",
        "local_shell",
    ):
        verdict = ask_on_os_tools(_event(tool, command="ls"))
        assert verdict["result"] == "ASK"
        assert f"call {tool}('ls')" in verdict["reason"]
    assert ask_on_os_tools(_event("Bash", command="ls"))["result"] == "ASK"
    assert ask_on_os_tools(_event("not_a_tool"))["result"] == "ALLOW"


def test_read_only_os_denies_apply_patch() -> None:
    evaluate = read_only_os()
    patch = _patch("*** Add File: new.py", "+x")
    assert evaluate(_event("apply_patch", command=patch), {})["result"] == "DENY"
    assert evaluate(_event("Write", file_path="a.py"), {})["result"] == "DENY"
    assert evaluate(_event("Bash", command="ls"), {})["result"] == "ALLOW"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src\\a.py", "ALLOW"),
        ("src/sub\\a.py", "ALLOW"),
        ("..\\x", "DENY"),
        ("src\\..\\..\\x", "DENY"),
        ("subdir/..\\escape", "DENY"),
        ("C:\\x", "DENY"),
        ("\\\\server\\share\\x", "DENY"),
        ("\\\\?\\C:\\x", "DENY"),
        ("\\x", "DENY"),
        ("src/a.py", "ALLOW"),
        ("/etc/passwd", "DENY"),
    ],
)
def test_worktree_guard_backslash_paths(path: str, expected: str) -> None:
    evaluate = worktree_guard()
    for tool, key in (("Write", "file_path"), ("sys_os_write", "path")):
        assert evaluate(_event(tool, **{key: path}), {})["result"] == expected


@pytest.mark.parametrize(("path", "expected"), [("src/a.py", "ALLOW"), ("../a.py", "DENY")])
def test_codex_patch_paths(path: str, expected: str) -> None:
    patch = _patch(f"*** Update File: {path}")
    command = f"$p = 'C:\\Program Files\\apply_patch.exe'; & $p @'\n{patch}\n'@"
    assert _strictest_verdict("PowerShell", command)[0] == "ALLOW"
    for event in (
        _event("PowerShell", command=command),
        _event("PowerShell", command=f"$unused=1; {command}"),
        _event("Bash", command=command),
        _event("apply_patch", changes=[{"path": path, "kind": {"type": "update"}}]),
        _event("apply_patch", input=patch),
    ):
        assert worktree_guard()(event, {})["result"] == expected
        assert read_only_os()(event, {})["result"] == "DENY"


def test_worktree_guard_gates_every_apply_patch_path() -> None:
    evaluate = worktree_guard()
    inside = _patch("*** Update File: src\\a.py", "*** Add File: b.py")
    assert evaluate(_event("apply_patch", command=inside), {})["result"] == "ALLOW"
    outside = _patch("*** Update File: src/a.py", "*** Move to: ..\\escape.py")
    assert evaluate(_event("apply_patch", command=outside), {})["result"] == "DENY"
    absolute = _patch("*** Delete File: C:\\Windows\\x")
    assert evaluate(_event("apply_patch", command=absolute), {})["result"] == "DENY"
    assert evaluate(_event("apply_patch", command="*** Begin Patch"), {})["result"] == "DENY"
    changes = [{"path": "ok.py"}, {"path": "/etc/x", "kind": {"type": "update"}}]
    assert evaluate(_event("apply_patch", changes=changes), {})["result"] == "DENY"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("C:\\", "/"),
        ("C:", "/"),
        ("C:/", "/"),
        ("c:\\windows\\system32", "/usr/windows/system32"),
        ("C:\\Program Files (x86)\\x", "/usr/Program Files (x86)/x"),
        ("C:\\Users", "/home"),
        ("C:\\work\\x", "/work/x"),
        ("%USERPROFILE%", "~"),
        ("$env:USERPROFILE\\x", "~/x"),
        ("${env:SystemRoot}", "/usr/Windows"),
        ("/c", "/"),
        ("/mnt/c/Windows", "/usr/Windows"),
        ("/cygdrive/d", "/"),
        ("src\\a", "src/a"),
    ],
)
def test_to_posix_path(path: str, expected: str) -> None:
    assert to_posix_path(path) == expected


def test_analyze_command_reports_hazards_and_normalised_statements() -> None:
    analysis = analyze_command("Start-Process notepad; git.exe status")
    assert analysis.unanalysable
    assert "git status" in analysis.commands
    assert analyze_command(["git.exe", "push", "-f"]).commands == ["git push -f"]
    assert analyze_command("Format-Volume -DriveLetter D").disk_destruction


@pytest.mark.parametrize(
    "command", ["git.exe push -f", "GIT push -f", r"C:\tools\git.exe push -f"]
)
def test_github_policy_denies_windows_git_on_posix_shell_tools(command: str) -> None:
    for tool in ("Bash", "sys_os_shell"):
        assert _result(_GITHUB(_event(tool, command=command))) == "DENY"


def test_an_analysis_error_asks_instead_of_allowing(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.policies import windows_wrappers

    def broken(*_args: object, **_kwargs: object) -> None:
        raise ValueError("parser bug")

    monkeypatch.setattr(windows_wrappers, "analyze_command", broken)
    evaluator = windows_wrappers._shell_evaluator(
        lambda _event: None, {"Bash", "PowerShell"}, disk_deny_reason=None
    )
    event = {"type": "tool_call", "data": {"name": "PowerShell", "arguments": {"command": "x"}}}

    assert evaluator(event)["result"] == "ASK"


@pytest.mark.parametrize(
    "command",
    [
        "env rm -rf /etc",
        "env -u HOME rm -rf /etc",
        "FOO=1 rm -rf /etc",
        "sudo -u root rm -rf /etc",
        "nohup nice -n 5 rm -rf /etc",
        "timeout -s KILL 10 rm -rf /etc",
        "command rm -rf /etc",
    ],
)
def test_blast_radius_judges_the_command_behind_a_prefix(command: str) -> None:
    from omnigent.policies.builtins.orchestration import blast_radius

    evaluator = blast_radius(risky_action="DENY")
    event = {"type": "tool_call", "data": {"name": "Bash", "arguments": {"command": command}}}

    assert evaluator(event, {})["result"] == "DENY"


def test_env_split_string_runs_the_inner_command() -> None:
    from omnigent.policies.builtins.orchestration import blast_radius

    evaluator = blast_radius(risky_action="DENY")
    command = "env -S 'rm -rf /etc'"
    event = {"type": "tool_call", "data": {"name": "Bash", "arguments": {"command": command}}}

    assert evaluator(event, {})["result"] == "DENY"


def _shell_event(tool: str, command: object) -> dict[str, object]:
    return {"type": "tool_call", "data": {"name": tool, "arguments": {"command": command}}}


@pytest.mark.parametrize(
    ("tool", "command"),
    [
        ("PowerShell", r"Remove-Item -Recurse -Force C:\work\x"),
        ("shell", ["pwsh", "-Command", "Remove-Item -Recurse -Force x"]),
        ("PowerShell", "rm -rf x"),
    ],
)
def test_a_cel_rule_written_for_bash_also_judges_other_shells(tool: str, command: object) -> None:
    from omnigent.policies.builtins.cel import cel_policy

    evaluator = cel_policy(
        expression=(
            'event.type == "tool_call" && event.data.name == "Bash" '
            '&& event.data.arguments.command.contains("rm -rf") '
            '? {"result": "DENY", "reason": "no recursive deletes"} : null'
        )
    )

    assert evaluator(_shell_event(tool, command))["result"] == "DENY"
    assert evaluator(_shell_event(tool, "Get-ChildItem")) is None


def test_risk_points_for_bash_count_powershell_once() -> None:
    from omnigent.policies.builtins.risk_score import risk_score_policy

    evaluator = risk_score_policy(threshold=100, tool_points={"Bash": 10})

    verdict = evaluator(_shell_event("PowerShell", "Get-ChildItem"))

    # One state update carrying the Bash points: the call is scored once, not twice.
    assert verdict["result"] == "ALLOW"
    assert len(verdict["state_updates"]) == 1
    assert "10" in str(verdict["state_updates"][0])


_BS = chr(92)


@pytest.mark.parametrize(
    ("allowed", "command", "expected"),
    [
        ("C:@work@proj", "Set-Location C:@work@proj@src", "ALLOW"),
        ("C:@work@proj@", "Set-Location C:@work@proj", "ALLOW"),
        ("c:/work/proj", "Set-Location C:@WORK@Proj@src", "ALLOW"),
        ("C:@work@proj", "Push-Location 'C:@work@proj@a@b'", "ALLOW"),
        ("C:@work@proj", "git -C C:@work@proj@src status", "ALLOW"),
        ("C:@work@proj", "Set-Location C:@work@proj@..@other", "DENY"),
        ("C:@work@proj", "Set-Location C:@work@proj@..", "DENY"),
        ("C:@work@proj", "Set-Location C:@work@projX", "DENY"),
        ("C:@work@proj", "Set-Location C:@work@projX@src", "DENY"),
        ("C:@work@proj", "Set-Location D:@work@proj@src", "DENY"),
        ("C:@work@proj", "git -C D:@work@proj status", "DENY"),
        ("C:@work@proj", "Set-Location C:@", "DENY"),
        ("C:@work@proj", "Set-Location C:@work", "DENY"),
        ("C:@work@proj", "Set-Location src", "DENY"),
    ],
)
def test_working_dir_allowed_dirs_accept_windows_spellings(
    allowed: str, command: str, expected: str
) -> None:
    evaluate = block_working_dir_changes(allowed_dirs=[allowed.replace("@", _BS)])
    event = _event("PowerShell", command=command.replace("@", _BS))
    assert _result(evaluate(event)) == expected


_EDGE_ANCESTRY = (
    "$all = Get-CimInstance Win32_Process; $edge = $all | Where-Object Name -eq 'msedge.exe'; "
    "foreach ($r in $edge) { $id = $r.ParentProcessId; "
    "for ($i=0; $i -lt 6 -and $id; $i++) { $q = $all | Where-Object ProcessId -eq $id; "
    '"{0} pid={1}" -f $q.Name, $q.ProcessId; $id = $q.ParentProcessId } }'
)


def _strictest_verdict(tool: str, command: str) -> tuple[str, list[str]]:
    """The strictest verdict of the shell policies an agent's command usually meets."""
    verdicts = [
        _GITHUB(_event(tool, command=command)),
        _CD(_event(tool, command=command)),
        _BLAST_ASK(_event(tool, command=command), {}),
    ]
    order = ["ALLOW", "ASK", "DENY"]
    results = [_result(verdict) for verdict in verdicts]
    reasons = [verdict["reason"] for verdict in verdicts if verdict and verdict.get("reason")]
    return max(results, key=order.index), reasons


@pytest.mark.parametrize(
    ("tool", "command", "expected"),
    [
        # Variables, assignments and loops are PowerShell expressions, not commands.
        ("PowerShell", _EDGE_ANCESTRY, "ALLOW"),
        ("PowerShell", "$items = Get-ChildItem C:\\work; $items.Count; $n++", "ALLOW"),
        # An assignment's value still runs, and is judged like any command.
        ("PowerShell", "$x = Remove-Item -Recurse -Force C:\\Windows", "DENY"),
        ("PowerShell", "$x=Remove-Item -Recurse -Force C:\\Windows", "DENY"),
        ("PowerShell", "$out = git push --force", "DENY"),
        # Method calls that delete or run something, and commands named by a variable.
        ("PowerShell", "$f = Get-Item x; $f.Delete()", "ASK"),
        ("PowerShell", "$null = $dir.Delete($true)", "ASK"),
        ("PowerShell", "& $tool --run", "ASK"),
        ("PowerShell", '$p="git"; & "$p" status', "ALLOW"),
        ("PowerShell", "$p = 'git'\r\n& ${p} status", "ALLOW"),
        ("PowerShell", r"$p = 'C:\Program Files\python.exe'; & $P script.py", "ALLOW"),
        ("PowerShell", '$p="git.exe"; & $p push --force', "DENY"),
        ("PowerShell", "$p = 'git'; & $p status", "ALLOW"),
        ("PowerShell", "$p = 'git'; $p = 'python'; & $p status", "ASK"),
        ("PowerShell", "if ($ok) { $p = 'git' }; & $p status", "ASK"),
        ("PowerShell", "$p = $(Get-Command git); & $p status", "ASK"),
        ("PowerShell", "$p = git; & $p status", "ASK"),
        ("PowerShell", "& $p status; $p='git'", "ASK"),
        ("PowerShell", "$p='git'; if($x){$p='python'}; & $p status", "ASK"),
        ("PowerShell", "$p='git'; $p=Get-Tool; & $p status", "ASK"),
        ("PowerShell", "$p='git'; $P += '.exe'; & $p status", "ASK"),
        ("PowerShell", "$p='git'; foreach($p in 'python'){ & $p status }", "ASK"),
        ("PowerShell", "$p='git'; for($p='python'; $ok; $ok=$false){ & $p status }", "ASK"),
        ("PowerShell", "$p='git'; Set-Variable p 'python'; & $p status", "ASK"),
        ("PowerShell", "$p='git'; New-Variable p 'python' -Force; & $p status", "ASK"),
        ("PowerShell", "$p='git'; Write-Output python -OutVariable +p; & $p status", "ASK"),
        ("PowerShell", "$p='git'; ${local:P}='python'; & $p status", "ASK"),
        ("PowerShell", "$a=@('a.py'); $a+= 'b.py'; git add -- @a", "ASK"),
        ("PowerShell", "& $env:RUNNER status", "ASK"),
        ("PowerShell", "$files=@('a.py','b.py'); ruff format @files; git add -- @files", "ALLOW"),
        ("PowerShell", "git rev-parse HEAD '@{u}'", "ALLOW"),
        ("PowerShell", 'git commit -m "@mention fix"', "ALLOW"),
        (
            "PowerShell",
            "$b='work'; foreach($t in 'base','branch'){ "
            r'& "$b\venv-$t\Scripts\python.exe" -m pytest x }',
            "ALLOW",
        ),
        ("PowerShell", r'& "$b\git.exe" push --force', "DENY"),
        ("PowerShell", "$s='work'; $zip=Join-Path $s 'base.tar'; Remove-Item $zip", "ASK"),
        ("PowerShell", "$zip='base.tar'; Remove-Item -LiteralPath ${ZIP}", "ALLOW"),
        ("PowerShell", r"$p='C:\Windows'; Remove-Item -Recurse $p", "DENY"),
        ("PowerShell", "git rev-parse HEAD @{u}", "ALLOW"),
        ("PowerShell", "git rev-parse HEAD@{1}", "ALLOW"),
        ("PowerShell", "git rev-parse HEAD @{u=1}", "ASK"),
        ("PowerShell", "git status $(Get-Ref)", "ASK"),
        ("PowerShell", 'gh pr comment --body "note $(Get-Note)"', "ASK"),
        ("PowerShell", 'Remove-Item "dir/$(Get-Name)"', "ASK"),
        ("PowerShell", "$files=Get-Files; git add -- @files", "ASK"),
        ("PowerShell", "$other=1; $p='git'; & $p push --force", "DENY"),
        ("PowerShell", "$a='push','--force'; git @a", "DENY"),
        # Bash: a variable set to a literal earlier in the same command is known.
        ("Bash", 'R="D:/work/repo"; "$R/.venv/Scripts/python.exe" -m pytest -q', "ALLOW"),
        # A Bash variable head is left to the upstream policy, as on Linux.
        ("Bash", '"$UNSET/tool.exe" run', "ALLOW"),
    ],
)
def test_variables_ask_only_when_they_hide_what_runs(
    tool: str, command: str, expected: str
) -> None:
    result, reasons = _strictest_verdict(tool, command)
    assert result == expected, reasons


def test_unanalysable_reason_lists_each_problem_once() -> None:
    command = "& $tool; & $tool; $a.Delete(); $b.Kill(); $c.Start(); $d.MoveTo('x')"
    verdict, reasons = _strictest_verdict("PowerShell", command)
    assert verdict == "ASK"
    reason = next(text for text in reasons if text.startswith("Could not check"))
    # Five distinct problems ($tool twice counts once): three shown, two summarised.
    assert reason.count("cannot be checked") == 3
    assert reason.endswith("(and 2 more). Approve to run it?")


_POWERSHELL_HOST_SESSION = "powershell-host-session"
windows_host_dialect.record(_POWERSHELL_HOST_SESSION, runs_powershell=True)


def _shell_call(tool: str, command: str, *, powershell_host: bool) -> dict[str, Any]:  # type: ignore[explicit-any]
    event = _event(tool, command=command)
    if powershell_host:
        event["context"] = {"conversation_id": _POWERSHELL_HOST_SESSION}
    return event


_SHELL_SHAPES = [
    pytest.param("PowerShell", False, id="PowerShell"),
    pytest.param("sys_os_shell", True, id="sys_os_shell-powershell-host"),
    pytest.param("sys_os_shell", False, id="sys_os_shell-unrecorded-host"),
]


@pytest.mark.parametrize(("tool", "powershell_host"), _SHELL_SHAPES)
@pytest.mark.parametrize(
    "command",
    [
        "Remove-Item -Recurse -Force .\\x",
        "Remove-Item -LiteralPath 'x' -Recurse -Force",
        "Remove-Item -Path $p -Recurse -Force",
        "Remove-Item -LiteralPath (Join-Path (Get-Location) 'x') -Recurse -Force",
        "Remove-Item -LiteralPath (Join-Path (Get-Location) 'x') -Recurse -Force"
        " -ErrorAction Stop;"
        " if (Test-Path -LiteralPath (Join-Path (Get-Location) 'x')) { 'STILL_EXISTS' }"
        " else { 'REMOVED' }",
        "ri (Resolve-Path x) -Recurse",
        "Remove-Item $(Join-Path $PWD 'x') -Recurse -Force",
        "Remove-Item -Path @(Resolve-Path x) -Recurse",
        "Remove-Item -Path ((Get-Location).Path + '\\x') -Recurse",
        "Remove-Item -Path:(Resolve-Path x) -Recurse",
        "Remove-Item x,(Resolve-Path y) -Recurse",
        "Remove-Item -Recurse (Resolve-Path x",
        "Get-ChildItem (Resolve-Path x) -Recurse | Remove-Item -Force",
        "gci x -Recurse | Remove-Item -Force -ErrorAction (Get-Pref)",
    ],
)
def test_blast_radius_denies_recursive_deletes_of_subexpression_paths(
    tool: str, powershell_host: bool, command: str
) -> None:
    event = _shell_call(tool, command, powershell_host=powershell_host)
    assert _result(_BLAST_DENY(event, {})) == "DENY"


@pytest.mark.parametrize(("tool", "powershell_host"), _SHELL_SHAPES)
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("Remove-Item (Resolve-Path x)", "ASK"),
        ("Get-ChildItem (Resolve-Path x) | Select-Object -First 1", "ALLOW"),
    ],
)
def test_blast_radius_treats_a_subexpression_path_like_a_variable(
    tool: str, powershell_host: bool, command: str, expected: str
) -> None:
    event = _shell_call(tool, command, powershell_host=powershell_host)
    assert _result(_BLAST_DENY(event, {})) == expected


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (
            "Remove-Item -LiteralPath (Join-Path (Get-Location) 'x') -Recurse -Force",
            ["get-location", "join-path '$(...)' x", "rm -rf"],
        ),
        ("Remove-Item -Path @(Resolve-Path x) -Recurse", ["resolve-path x", "rm -rf"]),
        ("Remove-Item x,$(Resolve-Path y) -Recurse", ["resolve-path y", "rm -rf x"]),
        # The statements inside a subexpression are judged too.
        (
            "Remove-Item (Remove-Item -Recurse -Force C:\\Windows) -Force",
            ["rm -rf /usr/Windows", "rm"],
        ),
        # A piped delete reads the listing at its own level, not the one in its argument.
        (
            "gci x -Recurse | Remove-Item -Force -ErrorAction (Get-Pref)",
            ["gci x -Recurse", "get-pref", "rm -rf x"],
        ),
        ("cd $(Resolve-Path ..)", ["resolve-path ..", "cd '$(...)'"]),
        (
            "$files=@('a.py','b.py'); ruff format @files; git add -- @FILES",
            ["ruff format @files", "git add -- a.py b.py"],
        ),
        ("$files='a.py','b.py'; Remove-Item -LiteralPath $files", ["rm a.py b.py"]),
        (
            "$files=@('a''b.py',\n'c.py') # staged files\ngit add -- @files",
            [shlex.join(["git", "add", "--", "a'b.py", "c.py"])],
        ),
        ("$message='git push --force'; git status", ["git status"]),
        ("gh pr comment --body '@user'", ["gh pr comment --body @user"]),
        ("(Get-ChildItem x) | Remove-Item -Recurse", ["get-childitem x", "rm -rf x"]),
    ],
)
def test_analyze_command_keeps_subexpression_arguments_in_their_statement(
    command: str, expected: list[str]
) -> None:
    assert analyze_command(command, powershell=True).commands == expected


def test_working_dir_policy_denies_a_subexpression_directory_change() -> None:
    for command in ("Set-Location (Join-Path $HOME 'x')", "cd $(Resolve-Path ..)"):
        assert _result(_CD(_event("PowerShell", command=command))) == "DENY"


def _verdicts(tool: str, command: str, *, powershell_host: bool) -> tuple[str, str, str]:
    event = _shell_call(tool, command, powershell_host=powershell_host)
    return _result(_CD(event)), _result(_BLAST_ASK(event, {})), _result(_GITHUB(event))


# pwsh 7.6 passes ``HEAD@{1}`` as ``HEAD@`` plus a script block that is not run, and a bare
# ``@{u}`` is a parse error that runs nothing: none of these spellings executes anything.
@pytest.mark.parametrize(
    "command",
    [
        "git log @{u}..HEAD",
        "git rev-parse @{upstream}",
        "git rev-parse HEAD @{u}",
        "git rev-parse HEAD@{1}",
        "git stash show stash@{0}",
        "git rev-parse HEAD @{push}",
        "git diff @{-1}",
        "git push origin @{u}",
        "git push --force origin @{u}",
        "git reset --soft @{u}",
        "git reset --hard origin/main",
        "git rev-parse HEAD '@{u}'",
    ],
)
def test_git_revisions_get_the_same_verdicts_as_on_bash(command: str) -> None:
    bash = _verdicts("Bash", command, powershell_host=False)
    assert _verdicts("PowerShell", command, powershell_host=False) == bash
    assert _verdicts("sys_os_shell", command, powershell_host=True) == bash


@pytest.mark.parametrize(
    "command",
    ["git reset --hard @{u}", "git reset --hard HEAD@{1}", "git reset @{upstream} --hard"],
)
def test_hard_reset_to_a_revision_asks_on_powershell_and_is_as_upstream_on_bash(
    command: str,
) -> None:
    # Upstream does not see behind ``@{``: PowerShell keeps the ASK it had; Bash is unchanged.
    for tool, host in (("PowerShell", False), ("sys_os_shell", True)):
        assert _verdicts(tool, command, powershell_host=host)[1] == "ASK"
    event = _shell_call("Bash", command, powershell_host=False)
    upstream = getattr(blast_radius, patches._ORIGINAL_ATTR)()
    assert _result(upstream(event, {})) == _verdicts("Bash", command, powershell_host=False)[1]


@pytest.mark.parametrize("command", ["git rev-parse HEAD @{u=1}", "git rev-parse HEAD @{a=1}"])
def test_a_hashtable_argument_is_not_a_revision(command: str) -> None:
    assert _verdicts("PowerShell", command, powershell_host=False) == ("ASK", "ASK", "ASK")


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("$files = @(\n  'a.py'\n  'b.py'\n)\ngit add -- @files", ["git add -- a.py b.py"]),
        ("$files = @('a.py'\n'b.py'); Remove-Item -LiteralPath $files", ["rm a.py b.py"]),
        ("$files = @('a.py'\n$b); git add -- @files", None),
    ],
)
def test_a_multi_line_literal_array_is_read_like_a_comma_list(
    command: str, expected: list[str] | None
) -> None:
    analysis = analyze_command(command, powershell=True)
    if expected is None:
        assert analysis.unanalysable
    else:
        assert analysis.commands == expected
        assert not analysis.unanalysable


@pytest.mark.parametrize("tool", ["PowerShell", "sys_os_shell", "Bash"])
@pytest.mark.parametrize(
    "command",
    [
        "echo \u201c'\u201d ; Remove-Item -Recurse -Force src ; \u201c'\u201d",
        'echo \u2018"\u2019 ; Remove-Item -Recurse -Force src ; \u2018"\u2019',
        "echo \u201ex\u201d ; Remove-Item -Recurse -Force src",
        "Remove-Item \u2013Recurse \u2014Force src",
        "Remove-Item \u2015Recurse src",
    ],
)
def test_typographic_quotes_and_dashes_are_read_like_powershell_does(
    tool: str, command: str
) -> None:
    event = _shell_call(tool, command, powershell_host=tool == "sys_os_shell")
    assert _result(_BLAST_ASK(event, {})) == "ASK"


@pytest.mark.parametrize(
    ("tool", "powershell_host"), [("PowerShell", False), ("sys_os_shell", True)]
)
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("Get-Item 'function:cd..'", "ASK"),
        (r"Get-Item 'function:\cd..'", "ASK"),
        ("Get-Item Function:/cd..", "ASK"),
        (r"Get-Item 'function:.\cd..'", "ASK"),
        (r"Get-Item Microsoft.PowerShell.Core\Function::cd..", "ASK"),
        ("Get-Item function:*d..", "ASK"),
        ("Get-Item function:?d..", "ASK"),
        ("Get-Item function:[c]d..", "ASK"),
        ("Get-Item function:'cd..'", "ASK"),
        ("Get-Item function:`cd..", "ASK"),
        ("Get-Item function:$name", "ASK"),
        # Quotes and backticks inside the path are not part of it.
        ("Copy-Item function:''cd.. function:''up; up", "ASK"),
        ('Copy-Item function:""cd.. function:""up; up', "ASK"),
        ("Copy-Item fun`ction:cd.. fun`ction:up; up", "ASK"),
        ("cpi -Path:function:cd.. -Destination x", "ASK"),
        ("$c = 'Copy-Item'; & $c function:cd.. function:up; up", "ASK"),
        ("Join-Path function: cd..", "ASK"),
        ("Copy-Item (Join-Path function: cd..) (Join-Path function: up); up", "ASK"),
        # The drive as a variable, and a path that reaches the item command another way.
        ("${function:up} = ${function:cd..}; up", "ASK"),
        ("${fun`ction:up} = ${fun`ction:cd..}; up", "ASK"),
        ("$a='function:cd..'; $b='function:up'; Copy-Item $a $b; up", "ASK"),
        ("$a, $b = 'function:cd..', 'function:up'; Copy-Item $a $b; up", "ASK"),
        ("$a = @('x', 'function:cd..'); Copy-Item $a[1] $b; up", "ASK"),
        ("foreach ($p in 'function:cd..') { Rename-Item $p up }; up", "ASK"),
        ("$h=@{Path='function:cd..'; NewName='up'}; Rename-Item @h; up", "ASK"),
        ("$h=@{Path = 'function:cd..'; NewName = 'up'}; Rename-Item @h; up", "ASK"),
        ("'function:cd..' | Rename-Item -NewName up; up", "ASK"),
        ("Write-Output 'function:cd..' | Rename-Item -NewName up; up", "ASK"),
        ("$ExecutionContext.InvokeProvider.Item.Get('function:cd..')", "ASK"),
        ("git commit -m 'fix function: keep the name'", "ALLOW"),
        ("git commit -m 'function:cd is checked'", "ALLOW"),
        ('rg "function:" src', "ALLOW"),
        (r"rg 'function:\s' src", "ALLOW"),
        ('rg "function:[a-z]" src', "ALLOW"),
        ("$hits = rg 'function:cd' src", "ALLOW"),
        ("Select-String -Pattern 'function:.*' x.py", "ALLOW"),
        ("Get-ChildItem src | Select-String 'function:.*'", "ALLOW"),
    ],
)
def test_the_function_drive_asks(
    tool: str, powershell_host: bool, command: str, expected: str
) -> None:
    event = _shell_call(tool, command, powershell_host=powershell_host)
    assert _result(_BLAST_ASK(event, {})) == expected
    # The folder policy may already deny a spelling that it reads as ``cd``.
    assert (_result(_CD(event)) == "ALLOW") is (expected == "ALLOW")


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ('"abc"', "ALLOW"),
        ("'start'", "ALLOW"),
        ('"count: $n"', "ALLOW"),
        ('Get-Date; "done: $n of $total"', "ALLOW"),
        ('if ($ok) { "ok: $n" } else { "failed: $n" }', "ALLOW"),
        ('"today is $(Get-Date)"', "ALLOW"),
        ('"it\'s a ""quoted"" $word"', "ALLOW"),
        # What a subexpression in the string runs is still judged.
        ('"abc $(git push --force)"', "DENY"),
        ('"abc $(Set-Location ..)"', "DENY"),
        ('"abc $(Start-Process notepad)"', "ASK"),
        # Running the string, or passing it on, is not the same as printing it.
        ("& 'start'", "ASK"),
        ('& "$tool"', "ASK"),
        (". 'start'", "ASK"),
        ("'x' | iex", "ASK"),
        ("'C:\\work' | Remove-Item -Recurse", "ASK"),
        ("'function:cd..' | Rename-Item -NewName up", "ASK"),
        ("('function:cd..')", "ASK"),
        ("start", "ASK"),
        ('"sta"rt', "ASK"),
        ('"C:\\Program Files\\Git\\cmd\\git.exe" push -f', "DENY"),
    ],
)
def test_a_statement_that_is_only_a_string_prints_it(command: str, expected: str) -> None:
    assert _strictest_verdict("PowerShell", command)[0] == expected
    # Upstream also reads a ``sys_os_shell`` text as Bash, where ``"$(...)"`` names a command.
    if "$(" not in command:
        verdicts = _verdicts("sys_os_shell", command, powershell_host=True)
        assert max(verdicts, key=["ALLOW", "ASK", "DENY"].index) == expected


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (r'sed -n 1,50p a.py; rg -n "\"thread/(start|resume|fork)\"" src | head -20', "ALLOW"),
        (r'rg -n "\"(stop|start)\"" src', "ALLOW"),
        # Bash reads the word itself somewhere, or it starts something.
        (r'rg "\"a\"" src; start evil.exe', "ASK"),
        (r'rg "\"(start|a)\"" src; echo evil.exe | start', "ASK"),
        (r'rg "\"(start|a)\"" src; S=start; $S evil.exe', "ASK"),
        (r'rg "\"(start|a)\"" "$(start)"', "DENY"),
        (r'echo "\"(a|start evil.exe)\""', "ASK"),
        ("(start | cat)", "ASK"),
        ("start {evil.exe,}", "ASK"),
    ],
)
def test_start_inside_a_bash_search_pattern_runs_nothing(command: str, expected: str) -> None:
    result, reasons = _strictest_verdict("Bash", command)
    assert result == expected, reasons


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("grep -rn 'x' deploy/kubectl/apply.yaml", "ALLOW"),
        ("rg -n image deploy/helm/deploy.yaml 2>&1 | head -20", "ALLOW"),
        ("rg -n 'terraform destroy|image' docs", "ALLOW"),
        ("cat deploy/helm/a.yaml | grep deploy; wc -l deploy/helm/deploy.yaml", "ALLOW"),
        ("grep -rn 'git reset --hard origin/' docs", "ALLOW"),
        # Something else runs, or may run what was found.
        ("grep -q x a.txt && kubectl apply -f deploy/a.yaml", "ASK"),
        ("cat deploy/a.yaml | kubectl apply -f -", "ASK"),
        ("grep 'kubectl delete' notes.txt | sh", "ASK"),
        ("grep -l x deploy/helm/deploy | xargs kubectl delete -f", "ASK"),
        ('grep "$(kubectl delete pod a)" a.txt', "ASK"),
        ("cat <(kubectl delete pod a)", "ASK"),
        ("rg --pre 'kubectl delete' x", "ASK"),
        ("rg --p''re 'kubectl delete' x", "ASK"),
        # The shell makes ``--pre=sh`` of these.
        ("rg . ./helm-deploy.sh --pr{e,e}=sh", "ASK"),
        ("rg . ./helm-deploy.sh --pr$@e=sh", "ASK"),
        (r"rg . ./helm-deploy.sh $'\x2d\x2dpre=sh'", "ASK"),
        ("rg . ./helm-deploy.sh ('--pr' + 'e=sh')", "ASK"),
        ("rg . ./helm-deploy.sh --pr`e=sh", "ASK"),
        ("grep 'kubectl delete' notes.txt > run.sh", "ASK"),
        ("ssh host kubectl delete pod a", "ASK"),
        # Another shell than Bash ends the string earlier, and runs what is behind it.
        (r'rg "\"a|kubectl delete pod a #" src', "ASK"),
        (r'grep "a\" ; kubectl --context (gc c) delete pod a #"', "ASK"),
        ("rg 'a & kubectl delete pod a' src", "ASK"),
        ("rg 'a|rm -rf /' src", "ASK"),
        # PowerShell starts a new line there.
        ("rg a src\rkubectl delete pod a", "ASK"),
    ],
)
def test_words_in_a_search_or_a_path_are_not_a_risky_command(
    tool: str, command: str, expected: str
) -> None:
    assert _blast(_BLAST_ASK, tool, command) == expected


@pytest.mark.parametrize(
    "command",
    [
        'cmd /c "cat x %A% gh pr merge 1"',
        'cmd /c "cat x ^ kubectl delete pod a"',
        'cmd /v:on /c "cat x !A! gh pr merge 1"',
    ],
)
def test_a_search_that_cmd_may_change_is_judged_whole(command: str) -> None:
    """``A`` may hold ``&``."""
    encoded = base64.b64encode(command.encode("utf-16-le")).decode()
    assert _blast(_BLAST_ASK, "PowerShell", command) == "ASK"
    assert _blast(_BLAST_ASK, "Bash", f"pwsh -EncodedCommand {encoded}") == "ASK"


def test_powershell_ends_a_string_at_an_escaped_quote() -> None:
    """There ``start`` stands outside the string and does run."""
    assert _strictest_verdict("PowerShell", r'rg "\"(start|a)\"" src')[0] == "ASK"


@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("@'\nvalue $name\n'@ | Set-Content a.txt", "ALLOW"),
        ("@'\nit's `$(x) \"$name\n'@ | Set-Content a.txt; git status", "ALLOW"),
        ("$x = @'\nvalue $name\n'@", "ALLOW"),
        ('$x = @("a$b", "c")', "ALLOW"),
        ('$x = @("a$b"\n"c")\n$x.Count', "ALLOW"),
        ('$x = "value $name"', "ALLOW"),
        ('[System.IO.File]::ReadAllText("a.txt").Length', "ALLOW"),
        ('$text = [IO.File]::ReadAllText("$dir\\a.txt")', "ALLOW"),
        # The text is run, or sent to a command that uses it.
        ("& @'\nvalue$name\n'@", "ASK"),
        (". @'\nvalue$name\n'@", "ASK"),
        ("@'\nvalue $name\n'@ | iex", "ASK"),
        ("@'\nvalue $name\n'@ | cmd", "ASK"),
        ("@'\nC:\\Users$name\n'@ | Remove-Item -Recurse", "ASK"),
        ("@'\nfunction:$name\n'@ | Rename-Item -NewName up", "ASK"),
        ('$x = "a$b", "c"; & $x', "ASK"),
        ("$x = 'git'; $x = \"$tool\"; & $x status", "ASK"),
        ("$x = 'git'; @'\nit is\n'@; $x = Get-Tool; & $x status", "ASK"),
        ("$x = \"$y\"; $y = 'git'; & $y status", "ASK"),
        ('$x = "${function:cd}"', "ASK"),
        ('& "a$b", "c"', "ASK"),
        ('[System.IO.File]::ReadAllText("a.txt") | iex', "ASK"),
        ('& [System.IO.File]::ReadAllText("a.txt")', "ASK"),
        ('[System.IO.File]::ReadAllText("a.txt").Invoke("b")', "ASK"),
        ('[System.IO.File]::WriteAllText("a.txt", "b")', "ASK"),
        # ``@'`` inside a word starts a plain string, so ``$p`` gets its second value.
        ("$p='git'; echo a@'\n'; $p='python'; echo '\n'@x; & $p status", "ASK"),
        ("$p='git'; echo a@'\n'; $p='python'; echo '\n'@(1); & $p status", "ASK"),
        ("$p='git'; echo a@'\n'; $p='python'; echo \"\n'@\"; & $p status", "ASK"),
        ("$p='git'; echo a=@'\n'; $p='python'; echo '\n'@; & $p status", "ASK"),
        ("$p='git'; echo $q@'\n'; $p='python'; echo '\n'@; & $p status", "ASK"),
        ("$p='git'; echo 'b'@'\n'; $p='python'; echo '\n'@; & $p status", "ASK"),
        ('$p="git"; echo a@"\n"; $p="python"; echo "\n"@x; & $p status', "ASK"),
        ("$p='git'; echo a@(\"a$b\"); $p='python'; & $p status", "ASK"),
        ("$p='git'; $x = @(\"a$b\"; $p='python'); & $p status", "ASK"),
        ("$p='git'; $x = \"a$b\" + ($p='python'); & $p status", "ASK"),
        ("$p='git'; $x = @'\n'@ + ($p='python'); & $p status", "ASK"),
        ("$p='git'; [IO.File]::ReadAllText('a') + ($p='python'); & $p status", "ASK"),
        ('Remove-Item -Recurse a,\n[System.IO.File]::ReadAllText("a.txt")', "ASK"),
        # What a text assignment put in the variable is not known.
        ('$x = "C:\\$b"; Remove-Item -Recurse -Force $x', "ASK"),
        ("$x = 'build'; $x = \"C:\\$b\"; Remove-Item -Recurse -Force $x", "ASK"),
        ("$x = @'\nC:\\$b\n'@; Remove-Item -Recurse -Force $x", "ASK"),
        ('$x = @("..$b", "c"); Remove-Item -Recurse -Force $x', "ASK"),
        ('$x = [IO.File]::ReadAllText("a.txt"); Remove-Item -Recurse -Force $x', "ASK"),
        ('$x = "C:\\$b"; $x | Remove-Item -Recurse', "ASK"),
        # Something behind the text, or in it, runs.
        ("@'\nvalue $name\n'@; git push -f origin main", "DENY"),
        ("@'\nvalue $name\n'@\ngit push -f origin main\n@'\n'@", "DENY"),
        ("$x = @'\nvalue $name\n'@\ngit push -f origin main", "DENY"),
        ('@"\n$(git push -f origin main)\n"@ | Set-Content a.txt', "DENY"),
        ('$x = @("a$b", (git push -f origin main))', "DENY"),
        ('$x = @("a$b", "$(git push -f origin main)")', "DENY"),
        ("[System.IO.File]::ReadAllText((git push -f origin main)).Length", "DENY"),
        ('[System.IO.File]::ReadAllText("$(git push -f origin main)")', "DENY"),
    ],
)
def test_text_with_a_variable_in_it_names_no_command(
    command: str, expected: str, line_end: str
) -> None:
    result, reasons = _strictest_verdict("PowerShell", command.replace("\n", line_end))
    assert result == expected, reasons


def test_a_quoted_drive_name_alone_is_not_a_drive_switch() -> None:
    assert _result(_CD(_event("PowerShell", command='"D:"'))) == "ALLOW"
    assert _result(_CD(_event("PowerShell", command="D:"))) == "DENY"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("Set-Alias up cd..; up", "DENY"),
        ("sal up Set-Location; up D:\\", "DENY"),
        ("New-Alias -Name up -Value 'cd..'; up", "DENY"),
        ("nal -Value:popd -Name:up; up", "DENY"),
        ("Set-Alias -Force -Name up Push-Location; up D:\\", "DENY"),
        ("Set-Alias up D:; up", "DENY"),
        ("$t = 'cd..'; Set-Alias up $t; up", "ASK"),
        ("Set-Alias cd z", "ALLOW"),
        ("Set-Alias -Name cd -Value z -Option AllScope", "ALLOW"),
        ("Set-Alias ll Get-ChildItem", "ALLOW"),
    ],
)
def test_an_alias_to_a_directory_command_is_judged_like_the_command(
    command: str, expected: str
) -> None:
    assert _result(_CD(_event("PowerShell", command=command))) == expected


@pytest.mark.parametrize("tool", ["PowerShell", "powershell", "shell_command"])
def test_allowed_tools_covers_the_shells_of_windows_hosts(tool: str) -> None:
    event = {"type": "tool_call", "target": tool, "data": {"name": tool, "arguments": {}}}

    assert allow_only_tools(groups=["files_and_shell"])(event) is None
    assert allow_only_tools(groups=["web"])(event)["result"] == "DENY"
