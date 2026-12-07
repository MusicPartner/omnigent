"""Here-documents are classified instead of refused outright."""

from __future__ import annotations

import shlex

import pytest

from omnigent.policies.builtins._shell import (
    MAX_SHELL_NESTING,
    UnsupportedShellSyntax,
    real_invocation_tokens,
    split_command_segments,
    unwrap_shell_command,
)
from omnigent.policies.builtins.github import github_policy
from omnigent.policies.builtins.working_dir import block_working_dir_changes
from omnigent.policies.schema import PolicyResponse
from tests.policies.builtins.helpers import tool_call_event


def _action(result: PolicyResponse | None) -> str:
    return result["result"] if result else "ALLOW"


def _shell_event(command: str):
    return tool_call_event("sys_os_shell", {"command": command})


@pytest.mark.parametrize(
    "command,expected",
    [
        ("python - <<'EOF'\nprint(1)\nEOF", ["python -"]),
        ('cat >> notes.txt <<"EOF"\ncd /etc\nEOF', ["cat >> notes.txt"]),
        ("cat <<EOF\nplain $HOME text\nEOF", ["cat"]),
        ("cat <<-EOF\n\tbody\n\tEOF\necho next", ["cat", "echo next"]),
        ("cat <<'EOF' && echo after\nbody\nEOF\necho next", ["cat", "echo after", "echo next"]),
        ("rm -rf / <<'EOF'\nbody\nEOF", ["rm -rf /"]),
        ("sh -c 'cat' <<'EOF'\ncd /etc\nEOF", ["sh -c 'cat'"]),
        ("cat <<ONE <<TWO\nfirst\nONE\nsecond\nTWO", ["cat"]),
    ],
)
def test_literal_heredoc_keeps_the_command_line_and_skips_the_body(
    command: str, expected: list[str]
) -> None:
    assert split_command_segments(command) == expected


@pytest.mark.parametrize("interpreter", ["bash", "sh", "zsh", "/bin/bash -e", "sudo bash"])
def test_shell_interpreter_heredoc_body_is_analysed_as_a_command(interpreter: str) -> None:
    (segment,) = split_command_segments(f"{interpreter} <<'EOF'\ncd /etc\ngit push\nEOF")
    assert (
        unwrap_shell_command(real_invocation_tokens(shlex.split(segment))) == "cd /etc\ngit push\n"
    )


@pytest.mark.parametrize(
    "command,completed",
    [
        ("cat <<EOF\n$(date)\nEOF", ["cat"]),
        ("cat <<EOF\n`date`\nEOF", ["cat"]),
        ("cat <<EOF\n${HOME}\nEOF", ["cat"]),
        ("pwsh <<'EOF'\nGet-Date\nEOF", ["pwsh"]),
        ("cmd.exe <<'EOF'\ndir\nEOF", ["cmd.exe"]),
        ("bash <<ONE <<TWO\nfirst\nONE\nsecond\nTWO", ["bash -c 'first\n'"]),
        ("cat <<'EOF' $(date)\nbody\nEOF", []),
        ("cat <<<text", []),
        ("cat <<EOF\nunterminated", ["cat"]),
    ],
)
def test_unclassifiable_heredoc_still_requires_approval(
    command: str, completed: list[str]
) -> None:
    with pytest.raises(UnsupportedShellSyntax, match="require approval") as error:
        split_command_segments(command)
    assert error.value.completed_segments == completed


@pytest.mark.parametrize(
    "command,expected",
    [
        ("python - <<'EOF'\nprint(1)\nEOF", "ALLOW"),
        ("cat > notes.txt <<'EOF'\nhello\nEOF", "ALLOW"),
        ("cat <<EOF\nplain text\nEOF\nls", "ALLOW"),
        ("cd /etc <<'EOF'\nbody\nEOF", "DENY"),
        ("bash <<'EOF'\ncd /etc\nEOF", "DENY"),
        ("bash <<'EOF'\nls\nEOF", "ALLOW"),
        ("cat <<EOF\n$(cd /etc)\nEOF", "DENY"),
        ("pwsh <<'EOF'\ncd C:\\\nEOF", "DENY"),
        ("bash <<'EOF'\nbash <<'INNER'\ncd /etc\nINNER\nEOF", "DENY"),
    ],
)
def test_working_dir_policy_classifies_heredocs(command: str, expected: str) -> None:
    assert _action(block_working_dir_changes()(_shell_event(command))) == expected


def test_working_dir_policy_gates_deeply_nested_heredoc_scripts() -> None:
    body = "cd /etc"
    for level in range(MAX_SHELL_NESTING + 2):
        body = f"bash <<'E{level}'\n{body}\nE{level}"
    assert _action(block_working_dir_changes()(_shell_event(body))) == "DENY"


@pytest.mark.parametrize(
    "command,allowed",
    [
        ("cat <<'EOF'\ngit push origin main\nEOF", True),
        ("git status <<'EOF'\nbody\nEOF", True),
        ("bash <<'EOF'\ngit push origin main\nEOF", False),
        ("git push origin main <<'EOF'\nbody\nEOF", False),
    ],
)
def test_github_policy_classifies_heredocs(command: str, allowed: bool) -> None:
    assert (_action(github_policy()(_shell_event(command))) == "ALLOW") is allowed
