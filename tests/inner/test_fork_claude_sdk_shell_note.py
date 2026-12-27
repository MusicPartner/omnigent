"""A Claude SDK session without Bash is told which tool runs its shell commands."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from omnigent.inner.claude_sdk_executor import ClaudeSDKExecutor, PreparedClaudeCli

SHELL = {"name": "sys_os_shell", "description": "Run a command."}
NOTE = "This session has no `Bash` tool: run shell commands with `mcp__omnigent__sys_os_shell`."


async def _options(executor: ClaudeSDKExecutor, tools: list[dict[str, Any]]) -> Any:
    """The options a turn with *tools* starts the CLI with, stopping before it starts."""
    captured: list[Any] = []

    async def capture(_sdk: Any, *, options: Any, **_kwargs: Any) -> None:
        captured.append(options)
        raise RuntimeError("stop before the CLI starts")

    with (
        patch.object(executor, "_get_or_create_client_state", side_effect=capture),
        pytest.raises(RuntimeError, match="stop before the CLI starts"),
    ):
        async for _ in executor.run_turn([{"role": "user", "content": "hi"}], tools, "Be brief."):
            pass
    return captured[0]


@pytest.mark.parametrize("preset", [None, "claude_code"])
async def test_a_session_without_bash_names_its_shell_tool_once(preset: str | None) -> None:
    executor = ClaudeSDKExecutor(system_prompt_preset=preset)
    executor._prepared_cli = None

    for _turn in range(2):
        options = await _options(executor, [SHELL])

    prompt = options.system_prompt["append"] if preset else options.system_prompt
    assert prompt.startswith("Be brief.")
    assert prompt.count(NOTE) == 1
    # The note gives no new right.
    assert "Bash" not in options.tools


@pytest.mark.parametrize(
    ("sandboxed", "tools"),
    [(True, [SHELL]), (False, [{"name": "sys_os_read"}]), (False, [])],
    ids=["has-bash", "no-shell-tool", "no-tools"],
)
async def test_any_other_session_keeps_its_prompt(
    sandboxed: bool, tools: list[dict[str, Any]]
) -> None:
    executor = ClaudeSDKExecutor()
    executor._prepared_cli = (
        PreparedClaudeCli("/bin/wrapped", True, sandboxed=True) if sandboxed else None
    )

    options = await _options(executor, tools)

    assert ("Bash" in options.tools) is sandboxed
    assert "no `Bash` tool" not in (options.system_prompt or "")
