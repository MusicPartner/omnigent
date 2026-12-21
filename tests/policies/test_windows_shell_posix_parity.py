"""On a POSIX shell tool, the fork's shell wrappers keep the upstream verdict for POSIX commands.

The server that evaluates policies may be Linux, where PowerShell spellings inside
POSIX text are only words. Each wrapped policy is compared with the upstream factory
it wraps (``__fork_original__``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from omnigent._fork import patches
from omnigent.policies.builtins.github import github_policy
from omnigent.policies.builtins.gitlab import gitlab_policy
from omnigent.policies.builtins.orchestration import blast_radius
from omnigent.policies.builtins.working_dir import block_working_dir_changes

patches.install()

_Factory = Callable[..., Any]


def _event(tool: str, command: str) -> dict[str, Any]:  # type: ignore[explicit-any]
    return {"type": "tool_call", "data": {"name": tool, "arguments": {"command": command}}}


def _result(verdict: dict[str, Any] | None) -> str:  # type: ignore[explicit-any]
    return "ALLOW" if verdict is None else verdict["result"]


def _original(factory: _Factory) -> _Factory:
    return getattr(factory, patches._ORIGINAL_ATTR)


# (factory, keyword options, whether the evaluator takes a config argument)
_POLICIES = [
    pytest.param(blast_radius, {}, True, id="blast_radius"),
    pytest.param(blast_radius, {"gate_pushes": False}, True, id="blast_radius-no-gate"),
    pytest.param(blast_radius, {"risky_action": "DENY"}, True, id="blast_radius-deny"),
    pytest.param(github_policy, {}, False, id="github"),
    pytest.param(gitlab_policy, {}, False, id="gitlab"),
    pytest.param(block_working_dir_changes, {}, False, id="working_dir"),
]


def _verdict(factory: _Factory, options: dict[str, Any], config: bool, command: str) -> str:  # type: ignore[explicit-any]
    evaluate = factory(**options)
    event = _event("Bash", command)
    return _result(evaluate(event, {}) if config else evaluate(event))


@pytest.mark.parametrize(
    "command",
    [
        "$PYTHON -m pytest",
        '"$EDITOR" notes.txt',
        "${RUNNER} build",
        "grep -r SetCurrentDirectory src/",
        'echo "use -WorkingDirectory"',
        "grep -rn '[Environment]::CurrentDirectory' docs",
        "echo '$f.Delete($true)'",
        "./start",
        "./scripts/start --port 8080",
        "git push --force origin main",
        "git rev-parse HEAD '@{u}'",
        "git rev-parse HEAD @{u}",
        "git reset --hard @{u}",
        "git log @{u}..HEAD",
        'git commit -m "@mention fix"',
        "gh pr comment --body '@user'",
        "$a='push','--force'; git @a",
        "rm -rf /",
        "cd /etc",
        "ls -la",
    ],
)
@pytest.mark.parametrize(("factory", "options", "config"), _POLICIES)
def test_posix_commands_keep_the_upstream_verdict(
    factory: _Factory,
    options: dict[str, Any],  # type: ignore[explicit-any]
    config: bool,
    command: str,
) -> None:
    assert _verdict(factory, options, config, command) == _verdict(
        _original(factory), options, config, command
    )


@pytest.mark.parametrize(
    ("tool", "command"),
    [
        ("PowerShell", "iex 'x'"),
        ("PowerShell", "& $tool --run"),
        ("PowerShell", "[Environment]::CurrentDirectory = 'D:\\'"),
        ("Bash", 'pwsh -Command "Start-Process x"'),
    ],
)
def test_blast_radius_without_push_gating_never_asks_about_unanalysable_commands(
    tool: str, command: str
) -> None:
    assert _result(blast_radius(gate_pushes=False)(_event(tool, command), {})) == "ALLOW"
    assert _result(blast_radius()(_event(tool, command), {})) == "ASK"


@pytest.mark.parametrize(
    ("tool", "command"),
    [
        ("PowerShell", "grep -r SetCurrentDirectory src/"),
        ("PowerShell", "start notepad"),
        ("Bash", "start notepad"),
        ("Bash", 'cmd /c "start x"'),
        ("Bash", 'pwsh -c "$d.Delete($true)"'),
    ],
)
def test_powershell_and_cmd_text_still_asks(tool: str, command: str) -> None:
    assert _result(blast_radius()(_event(tool, command), {})) == "ASK"
