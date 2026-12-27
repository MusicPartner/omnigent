"""Tell a Claude SDK session without ``Bash`` which tool runs its shell commands.

Claude gets its own ``Bash`` only in a sandboxed CLI, so never on Windows. A model that knows
Claude Code calls ``Bash`` all the same, reads "No such tool available" and may give up instead
of using Omnigent's shell tool.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register

_SHELL = "mcp__omnigent__sys_os_shell"
SHELL_NOTE = f"This session has no `Bash` tool: run shell commands with `{_SHELL}`."


def _add_note(executor: Any, options: Any) -> None:
    prompt = options.system_prompt
    text = prompt.get("append") if isinstance(prompt, dict) else prompt
    # Upstream's own note on Omnigent's tool names is there only when the session reaches them.
    if (
        "Bash" in (options.tools or ())
        or _SHELL not in getattr(executor, "_fork_own_tools", ())
        or "`mcp__omnigent__" not in (text or "")
    ):
        return
    text = f"{text}\n\n{SHELL_NOTE}"
    options.system_prompt = {**prompt, "append": text} if isinstance(prompt, dict) else text


def _naming_the_shell(original: Callable[..., None], _module: Any) -> Callable[..., None]:
    @functools.wraps(original)
    def install(self: Any, sdk: Any, options: Any, session_key: str) -> None:
        original(self, sdk, options, session_key)
        _add_note(self, options)

    return install


register(
    Patch(
        "omnigent.inner.claude_sdk_executor",
        # Runs for every launch, once the options hold the final tools and prompt.
        "ClaudeSDKExecutor._install_framework_context_hook",
        _naming_the_shell,
        "3224af27a94a1dbc",
        "name the shell tool of a session without Bash",
    )
)
