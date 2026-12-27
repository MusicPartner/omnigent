"""Shell commands inside Claude Code skills and own commands reach the policies.

Claude Code runs them while it loads the skill, without a ``PreToolUse`` hook. From 2.1.332
it calls ``PreSkillShellCommand`` first, so that is the oldest Claude Code terminal that the
host starts. An older Claude Code opens a dialog on the hook's name, so where one can still
start (a wrapper, an unread version), its own setting turns these commands off. Claude Code
reads that setting once, at its start. The person is told when a skill lost a command to it.

The Claude SDK is not held to this version, so ``omni setup`` still manages its credentials.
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
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.launch_notes import post_note
from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from types import ModuleType

    import httpx

    from omnigent.harness_install_spec import HarnessInstallSpec
    from omnigent.inner.terminal import TerminalInstance

_logger = logging.getLogger(__name__)
_FIRST_VERSION = "2.1.332"
_INSTALL = "omnigent.onboarding.harness_install"
_TERMINAL_HARNESSES = ("claude-native", "native-claude")
# What Claude Code writes in a skill in place of the output of a command.
_LEFT_OUT = "[shell command execution disabled by policy]"
_NOTE = (
    "Shell commands in skills and custom commands are off in this session, because Omnigent "
    f"could not see in time that Claude Code is version {_FIRST_VERSION} or newer. To use them, "
    "restart the session's terminal; if they stay off, update Claude Code and start it "
    "directly, not through another program."
)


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
# The first run of a program file, as after an update, can take 12 s.
_FIRST_ANSWER_TIMEOUT_S = 15.0
_ASK_AGAIN_AFTER_S = 60.0
# What a program file answered, and until when that counts.
_answers: dict[tuple[str, int, int], tuple[str | None, float]] = {}
# The program files that have had their one long wait.
_asked: set[tuple[str, int, int]] = set()
_asking = threading.Lock()


def claude_version(binary: str) -> str | None:
    """The version that Claude Code at *binary* reports, or ``None`` without an answer in time.

    An unchanged program file is asked once per process. One that gave no answer may only have
    been slow, so it is asked again after a minute.
    """
    from omnigent.onboarding import harness_install as install

    file = install._binary_signature(binary)
    with _asking:
        if file in _answers and time.monotonic() < _answers[file][1]:
            return _answers[file][0]
        spec = install._HARNESS_INSTALL[install.ANTHROPIC_FAMILY]
        first = file is not None and file not in _asked
        timeout = _FIRST_ANSWER_TIMEOUT_S if first else _ANSWER_TIMEOUT_S
        version = install._harness_cli_version_string(spec, binary, timeout)
        if file is not None:
            _asked.add(file)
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
            "%s did not show in time that it is Claude Code %s or later: shell commands inside "
            "skills are off in this session",
            command,
            _FIRST_VERSION,
        )
        settings["disableSkillShellExecution"] = True
    bridge._write_json_file(path, settings)


def _ask_early() -> None:
    """Ask the Claude Code that a runner starts for its version, before the start needs it."""
    from omnigent.config import load_effective_config
    from omnigent.harness_startup_config import resolve_harness_command

    try:
        config = load_effective_config()
        command = resolve_harness_command("claude-native", default="claude", cfg=config)
        is_claude_since(command, _FIRST_VERSION)
    except Exception:  # the start asks again and reports what is wrong
        _logger.debug("could not ask Claude Code for its version early", exc_info=True)


def _ask_beside_the_start(
    original: Callable[..., Awaitable[Any]], _module: Any
) -> Callable[..., Awaitable[Any]]:
    @functools.wraps(original)
    async def launch(ctx: Any) -> Any:
        # A daemon thread: a program that never answers must not keep the runner open.
        threading.Thread(target=_ask_early, daemon=True).start()
        return await original(ctx)

    return launch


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
        f"run `claude update` on that host: Claude Code {_FIRST_VERSION} or newer is needed, "
        f"and it has {found or 'one whose version cannot be read'}"
    )


def _missing_cli(
    original: Callable[..., HarnessInstallSpec | None], module: ModuleType
) -> Callable[..., HarnessInstallSpec | None]:
    @functools.wraps(original)
    def missing_harness_cli(
        harness: str, timeout: float | None = None
    ) -> HarnessInstallSpec | None:
        spec = original(harness, timeout)
        if spec is None or harness not in _TERMINAL_HARNESSES:
            return spec
        if not module.harness_cli_binary(module.ANTHROPIC_FAMILY):
            return spec
        # A sub-agent's refusal quotes how to install the program; this one is there, but old.
        found = module.harness_cli_version(module.ANTHROPIC_FAMILY)[0]
        hint = (
            f"`claude update`. Found Claude Code {found or 'of an unreadable version'}, "
            f"needed is {_FIRST_VERSION} or newer"
        )
        return replace(spec, package=None, install_hint=hint)

    return missing_harness_cli


def _setup_hint(
    original: Callable[[str | None], str], module: ModuleType
) -> Callable[[str | None], str]:
    @functools.wraps(original)
    def harness_setup_hint(harness: str | None) -> str:
        return _update_hint(module, harness) or original(harness)

    return harness_setup_hint


def _prompt_install(original: Callable[..., bool], _module: ModuleType) -> Callable[..., bool]:
    @functools.wraps(original)
    def _prompt_install_harness(family: str, **options: Any) -> bool:
        from omnigent.onboarding import harness_install as install
        from omnigent.onboarding.interactive import console, select

        binary = install.harness_cli_binary(family)
        found = install.harness_cli_version(family)[0]
        spec = install.harness_install_spec(family)
        if family != install.ANTHROPIC_FAMILY or not (spec and binary and found):
            return original(family, **options)
        if install._harness_cli_version_satisfies(spec, binary):
            return original(family, **options)
        choice = select(
            f"Claude Code {found} is too old for terminal sessions, which need {_FIRST_VERSION} "
            "or newer. The Claude SDK works with it. Update it now?",
            ["Yes — update it", "No — continue to the credentials"],
            descriptions=[
                "Runs Claude Code's installer, then continues to the credentials.",
                "Claude terminal sessions stay unavailable until you run `claude update`.",
            ],
            clear_on_exit=True,
        )
        if choice == 0 and not install.install_harness_cli(family):
            console.print(
                "  [red]Update failed.[/red] Run it yourself: [bold]claude update[/bold]"
            )
        return choice >= 0

    return _prompt_install_harness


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


def _left_out(transcript: Path, start: int, end: int | None) -> bool:
    """Whether a skill lost a command in these bytes of *transcript*."""
    with transcript.open("rb") as file:
        file.seek(start)
        records = file.read(-1 if end is None else end - start)
    marker = _LEFT_OUT.encode()
    for line in records.splitlines() if marker in records else ():
        if marker not in line:
            continue
        try:
            record = json.loads(line)
        except ValueError:  # still being written
            continue
        # A person or the model can quote the words; Claude Code marks what it wrote itself.
        if record.get("type") == "user" and record.get("isMeta") is True:
            return True
    return False


def _is_off(bridge_dir: Path) -> bool:
    """Whether this session's start switched the commands off, and not the person's settings."""
    from omnigent.harnesses.claude_native import bridge

    path = bridge_dir / bridge._INVOCATION_SETTINGS_FILE
    return json.loads(path.read_text(encoding="utf-8")).get("disableSkillShellExecution") is True


async def _tell_if_left_out(
    client: httpx.AsyncClient,
    session_id: str,
    bridge_dir: Path,
    transcript: Path,
    start: int,
    end: int | None = None,
) -> None:
    import asyncio

    def left_out() -> bool:
        return _left_out(transcript, start, end) and _is_off(bridge_dir)

    try:
        if (end or transcript.stat().st_size) > start and await asyncio.to_thread(left_out):
            await post_note(client, session_id, code="claude_skill_shell_off", note=_NOTE)
    except (OSError, ValueError):
        _logger.debug("could not look for commands left out of skills", exc_info=True)


def _forward_items(original: Callable[..., Awaitable[Any]], _module: Any) -> Any:
    @functools.wraps(original)
    async def forward(**options: Any) -> Any:
        before = options["state"]
        after = await original(**options)
        # Up to here the server has everything, the person's own message first.
        await _tell_if_left_out(
            options["client"],
            options["session_id"],
            options["bridge_dir"],
            before.transcript_path,
            before.byte_offset or 0,
            after.byte_offset or 0,
        )
        return after

    return forward


def _forward_subagent(original: Callable[..., Awaitable[None]], _module: Any) -> Any:
    @functools.wraps(original)
    async def forward(**options: Any) -> None:
        entry = options["entry"]
        await original(**options)
        await _tell_if_left_out(
            options["client"],
            options["parent_session_id"],
            options["bridge_dir"],
            options["subagents_dir"] / f"agent-{entry.subagent_id}.jsonl",
            entry.byte_offset,
        )

    return forward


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
        _ask_beside_the_start,
        "b7d8bee39bec826b",
        "ask for the version while the rest of the start goes on",
        # Under the project's check: a refused start asks nothing.
        layer=1,
    )
)
for _attr, _factory, _fingerprint in (
    ("_forward_available_items", _forward_items, "a14eda3646360990"),
    ("_forward_one_subagent", _forward_subagent, "73fd9785ad0dce25"),
):
    register(
        Patch(
            "omnigent.harnesses.claude_native.forwarder",
            _attr,
            _factory,
            _fingerprint,
            "tell the person when a skill lost its shell commands",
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
        "missing_harness_cli",
        _missing_cli,
        "4d407fade7066381",
        "tell an agent whose sub-agent needs a newer Claude Code how to update it",
        # Above the check of acp_readiness.
        layer=1,
    )
)
register(
    Patch(
        "omnigent.cli_config",
        "_prompt_install_harness",
        _prompt_install,
        "a5532fd9f2ad7604",
        "let people who use only the Claude SDK decline the update of Claude Code",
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
