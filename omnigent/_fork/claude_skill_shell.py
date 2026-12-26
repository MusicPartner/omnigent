"""Shell commands inside Claude Code skills and own commands reach the policies.

Claude Code runs them while it loads the skill, without a ``PreToolUse`` hook. From 2.1.332
it calls ``PreSkillShellCommand`` first. An older Claude Code opens a dialog on that name,
so there its own setting turns these commands off.
"""

from __future__ import annotations

import functools
import json
import logging
import sys
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from types import ModuleType

    from omnigent.inner.terminal import TerminalInstance

_logger = logging.getLogger(__name__)
_FIRST_VERSION = "2.1.332"


def is_claude_since(command: str, version: str) -> bool:
    """Whether *command* is Claude Code itself, in *version* or later."""
    from omnigent._platform import resolve_cli_binary
    from omnigent.onboarding.harness_install import (
        _HARNESS_INSTALL,
        _harness_cli_version_satisfies,
    )
    from omnigent.onboarding.provider_config import ANTHROPIC_FAMILY

    binary = resolve_cli_binary(command)
    # A wrapper's --version need not be Claude Code's.
    if Path(command).stem != "claude" or binary is None:
        return False
    spec = replace(_HARNESS_INSTALL[ANTHROPIC_FAMILY], min_version=version)
    return _harness_cli_version_satisfies(spec, binary)


def cover_skill_commands(bridge_dir: Path, command: str) -> None:
    """Add the hook, or the setting for an older *command*, to the session's settings file."""
    from omnigent.harnesses.claude_native import bridge

    path = bridge_dir / bridge._INVOCATION_SETTINGS_FILE
    if not path.is_file():
        return
    settings = json.loads(path.read_text(encoding="utf-8"))
    # Registered together with the policy hooks, only for a session that has a server.
    if "PermissionRequest" not in settings.get("hooks", {}):
        return
    if is_claude_since(command, _FIRST_VERSION):
        hook = {
            "type": "command",
            "command": sys.executable,
            "args": [
                *("-X", "utf8", "-I", "-m", "omnigent.harnesses.claude_native.skill_shell_hook"),
                *("--bridge-dir", str(bridge_dir), "--temp-root", str(bridge._TRUSTED_PARENT)),
            ],
            "onFailure": "block",
        }
        settings["hooks"]["PreSkillShellCommand"] = [{"hooks": [hook]}]
    else:
        _logger.warning(
            "Shell commands inside skills and own commands are off in this session: %s is not "
            "Claude Code %s or later, so policies could not check them",
            command,
            _FIRST_VERSION,
        )
        settings["disableSkillShellExecution"] = True
    bridge._write_json_file(path, settings)


def _prepare(
    original: Callable[..., Awaitable[None]], module: ModuleType
) -> Callable[..., Awaitable[None]]:
    @functools.wraps(original)
    async def prepare(instance: TerminalInstance, *, bridge_dir: Path, **options: object) -> None:
        from omnigent.host.harness_startup import env_wrapper_launch

        # With a configured provider, ``omnigent claude`` starts ``env -u NAME claude``.
        wrapped = env_wrapper_launch(instance.command, instance.args, instance.env)
        command = wrapped.command if wrapped else instance.command
        # Before the caller's own settings are merged in, so both keep their hooks.
        await module._run_claude_settings_step(
            functools.partial(cover_skill_commands, bridge_dir, command)
        )
        await original(instance, bridge_dir=bridge_dir, **options)

    return prepare


register(
    Patch(
        "omnigent.harnesses.claude_native.caller_settings",
        "prepare_claude_caller_settings",
        _prepare,
        "3fdeb10261e8e457",
        "let policies judge the shell commands that a skill runs while it loads",
    )
)
