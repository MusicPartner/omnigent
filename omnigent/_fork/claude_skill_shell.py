"""Shell commands inside Claude Code skills and own commands reach the policies.

Claude Code runs them while it loads the skill, without a ``PreToolUse`` hook. From 2.1.332
it calls ``PreSkillShellCommand`` first. An older Claude Code opens a dialog on that name,
so there its own setting turns these commands off.
"""

from __future__ import annotations

import functools
import json
import logging
import math
import sys
import threading
import time
from collections.abc import Awaitable, Callable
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
    from packaging.version import InvalidVersion, Version

    from omnigent._platform import resolve_cli_binary

    binary = resolve_cli_binary(command)
    # A wrapper's --version need not be Claude Code's.
    if Path(command).stem != "claude" or binary is None:
        return False
    found = claude_version(binary)
    try:
        return found is not None and Version(found) >= Version(version)
    except InvalidVersion:
        return False


# The real program needs at most 0.9 s, also on a machine at its limit. The start of a terminal
# waits for the answer, and upstream's browser tests give a whole start 10 s.
_ANSWER_TIMEOUT_S = 2.0
_ASK_AGAIN_AFTER_S = 60.0
# What a program file answered, and until when that counts.
_answers: dict[tuple[str, int, int], tuple[str | None, float]] = {}
_asking = threading.Lock()


def claude_version(binary: str) -> str | None:
    """The version that the Claude Code at *binary* reports, or ``None`` without a quick answer.

    An unchanged program file is asked once per process. One that gave no answer may only have
    been slow, so it is asked again after a minute.
    """
    from omnigent.onboarding import harness_install as install

    file = install._binary_signature(binary)
    with _asking:
        if file in _answers and time.monotonic() < _answers[file][1]:
            return _answers[file][0]
        spec = install._HARNESS_INSTALL[install.ANTHROPIC_FAMILY]
        version = install._harness_cli_version_string(spec, binary, _ANSWER_TIMEOUT_S)
        if file is not None and version is None:
            _answers[file] = (None, time.monotonic() + _ASK_AGAIN_AFTER_S)
        elif file is not None and not _is_script(binary):
            _answers[file] = (version, math.inf)
        return version


def _is_script(binary: str) -> bool:
    """Whether *binary* only starts another file, which an update can change unnoticed.

    Upstream keeps the answer of such a file for a minute.
    """
    if Path(binary).suffix.lower() in {".cmd", ".bat", ".ps1"}:
        return True
    try:
        with open(binary, "rb") as file:
            return file.read(2) == b"#!"
    except OSError:
        return True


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
