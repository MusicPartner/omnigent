"""Shell commands inside Claude Code skills and own commands reach the policies.

Claude Code runs them while it loads the skill, without a ``PreToolUse`` hook. From 2.1.332
it calls ``PreSkillShellCommand`` first, so that is the oldest Claude Code terminal that the
host starts. An older Claude Code opens a dialog on the hook's name, so where one can still
start (a wrapper, an unread version), its own setting turns these commands off.

The Claude SDK is not held to this version.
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
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from types import ModuleType

    from omnigent.harness_install_spec import HarnessInstallSpec
    from omnigent.inner.terminal import TerminalInstance

_logger = logging.getLogger(__name__)
_FIRST_VERSION = "2.1.332"
_INSTALL = "omnigent.onboarding.harness_install"
_TERMINAL_HARNESSES = ("claude-native", "native-claude")
# Why the launch that runs now has these commands switched off, for the person to read.
_switched_off: ContextVar[list[str] | None] = ContextVar("claude_skill_shell_off", default=None)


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


def cover_skill_commands(bridge_dir: Path, command: str) -> str | None:
    """Add the hook, or the setting for an older *command*, to the session's settings file.

    :returns: What to tell the person when the setting switched these commands off.
    """
    from omnigent.harnesses.claude_native import bridge

    path = bridge_dir / bridge._INVOCATION_SETTINGS_FILE
    if not path.is_file():
        return None
    settings = json.loads(path.read_text(encoding="utf-8"))
    # Registered together with the policy hooks, only for a session that has a server.
    if "PermissionRequest" not in settings.get("hooks", {}):
        return None
    notice = None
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
        notice = (
            "Shell commands inside skills and own commands are off in this session, because "
            f"policies could not check them: {Path(command).name} did not show in time that it "
            f"is Claude Code {_FIRST_VERSION} or later. If Claude Code was only slow, restart "
            "the session's terminal in a minute. A program that starts Claude Code for you "
            "cannot show it: use Claude Code itself."
        )
        _logger.warning("%s", notice)
        settings["disableSkillShellExecution"] = True
    bridge._write_json_file(path, settings)
    return notice


def _install_specs(
    original: Callable[[], dict[str, HarnessInstallSpec]], module: ModuleType
) -> Callable[[], dict[str, HarnessInstallSpec]]:
    @functools.wraps(original)
    def _all_harness_install() -> dict[str, HarnessInstallSpec]:
        specs = original()
        claude = replace(specs[module.ANTHROPIC_FAMILY], min_version=_FIRST_VERSION)
        return {**specs, module.ANTHROPIC_FAMILY: claude}

    return _all_harness_install


def _update_hint(install: ModuleType, harness: str | None) -> str | None:
    """Return how to update a Claude Code that is too old for the terminal, else ``None``."""
    from omnigent.onboarding.harness_readiness import native_harness_terminal_supported

    # Without tmux or psmux that comes first, and upstream's hint names it.
    if harness not in _TERMINAL_HARNESSES or not native_harness_terminal_supported(
        "claude-native"
    ):
        return None
    # A missing program, and one that does not answer, are not old ones.
    if not install.harness_cli_binary(install.ANTHROPIC_FAMILY) or not install.missing_harness_cli(
        "claude-native", install.READINESS_CLI_PROBE_TIMEOUT_S
    ):
        return None
    found = install.harness_cli_version(install.ANTHROPIC_FAMILY)[0]
    return (
        f"run `claude update` on that machine: Claude Code {_FIRST_VERSION} or newer is needed, "
        f"and it has {found or 'one whose version cannot be read'}"
    )


def _setup_hint(
    original: Callable[[str | None], str], module: ModuleType
) -> Callable[[str | None], str]:
    @functools.wraps(original)
    def harness_setup_hint(harness: str | None) -> str:
        return _update_hint(module, harness) or original(harness)

    return harness_setup_hint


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
        notice = await module._run_claude_settings_step(
            functools.partial(cover_skill_commands, bridge_dir, command)
        )
        notices = _switched_off.get()
        if notice and notices is not None:
            notices.append(notice)
        await original(instance, bridge_dir=bridge_dir, **options)

    return prepare


def _telling_the_person(
    original: Callable[[Any], Awaitable[Any]], module: Any
) -> Callable[[Any], Awaitable[Any]]:
    @functools.wraps(original)
    async def launch(ctx: Any) -> Any:
        notices: list[str] = []
        token = _switched_off.set(notices)
        try:
            view = await original(ctx)
        finally:
            _switched_off.reset(token)
        if notices:
            await module._post_native_launch_notice(
                session_id=ctx.session_id,
                server_client=ctx.server_client,
                code="claude_skill_shell_off",
                notice=notices[0],
            )
        return view

    return launch


register(
    Patch(
        "omnigent.harnesses.claude_native.caller_settings",
        "prepare_claude_caller_settings",
        _prepare,
        "3fdeb10261e8e457",
        "let policies judge the shell commands that a skill runs while it loads",
    )
)
register(
    Patch(
        "omnigent.runner.native.orchestration",
        "_launch_claude",
        _telling_the_person,
        "b7d8bee39bec826b",
        "tell the person that shell commands inside skills are off",
        # Between omnigent_server_names and the check of an enforced connection.
        layer=1,
    )
)
register(
    Patch(
        _INSTALL,
        "_all_harness_install",
        _install_specs,
        "bb91af5520623931",
        "raise the oldest supported Claude Code to the one that asks about skill commands",
        # Above the specs that copilot_harness_install adds.
        layer=1,
    )
)
register(
    Patch(
        _INSTALL,
        "harness_setup_hint",
        _setup_hint,
        "6196f7ce55ffbb31",
        "say how to update where the host refuses a too old Claude Code",
        # Above the hints of windows_harness_cli, acp_readiness and copilot_native_install.
        layer=3,
    )
)
