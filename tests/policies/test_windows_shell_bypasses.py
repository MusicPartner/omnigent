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
