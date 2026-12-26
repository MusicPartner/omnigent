"""Fork-owned tests: a parent's assignment never becomes a shell command in its sub-agent."""

from __future__ import annotations

import pytest

from omnigent._fork import patches
from omnigent.harnesses.codex_native.shell_input import shell_command_from_input
from omnigent.runner import tool_dispatch


@pytest.mark.parametrize("text", ["!whoami", " \n! whoami", "!!whoami"])
@pytest.mark.parametrize("wrapped", [False, True])
def test_a_shell_escape_is_sent_as_text(text: str, wrapped: bool) -> None:
    patches.install()
    args: dict[str, object] = {"args": {"input": text, "purpose": "review"} if wrapped else text}

    message = tool_dispatch._subagent_message_from_args(args)

    assert message is not None
    assert message.endswith(text)
    assert message.startswith("[Message from the parent session]\n")
    assert shell_command_from_input(message) is None


@pytest.mark.parametrize("text", ["review this", "/review", "say hi!", ""])
def test_other_assignments_are_unchanged(text: str) -> None:
    patches.install()
    assert tool_dispatch._subagent_message_from_args({"args": text}) == text
    assert tool_dispatch._subagent_message_from_args({}) is None
