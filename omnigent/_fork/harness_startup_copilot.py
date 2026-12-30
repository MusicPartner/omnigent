"""Host launch settings of GitHub Copilot: its terminal, its SDK and an unconfigured ACP agent."""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from omnigent._fork.acp_launch_settings import (
    ACP_HARNESS_PREFIX,
    AcpLaunchSettingsHarnesses,
    describe_acp_startup,
    resolve_executable,
    runner_env,
)
from omnigent._fork.patches import Patch, register
from omnigent.acp_builtin_agents import COPILOT_CLI

if TYPE_CHECKING:
    from omnigent.host.harness_startup import HarnessStartup

COPILOT_SDK_HARNESS = "copilot"
COPILOT_ACP_HARNESS = f"acp:{COPILOT_CLI.slug}"
COPILOT_NATIVE_HARNESS = "copilot-native"
COPILOT_STARTUP_HARNESSES = frozenset(
    {COPILOT_SDK_HARNESS, COPILOT_ACP_HARNESS, COPILOT_NATIVE_HARNESS}
)

_DEFAULT_ACP_ARGV = (COPILOT_CLI.program, *COPILOT_CLI.args)
_SDK_RUNTIME_ENV = "COPILOT_CLI_PATH"
_SDK_RUNTIME_NAME = "copilot-runtime"


def describe_copilot_startup(harness: str) -> HarnessStartup:
    """Describe the launch of a Copilot harness on this host, reading the runner's environment.

    :param harness: ``copilot``, ``copilot-native`` or ``acp:copilot-cli``.
    :returns: Command, resolved executable, source, arguments and environment names.
    """
    env = runner_env()
    path = env.get("PATH", os.defpath)
    if harness == COPILOT_SDK_HARNESS:
        return _sdk_startup(env, path)
    from omnigent.onboarding import fork_copilot_install as install
    from omnigent.onboarding.fork_harness_state import named_command

    # Each program is found as its start finds it.
    found: dict[str, Any]
    if harness == COPILOT_NATIVE_HARNESS:
        startup = _inherited_startup(COPILOT_CLI.program, None, "default")
        found = {"resolved_path": install.copilot_terminal_path(path), **_configured_terminal()}
    else:
        startup = describe_acp_startup(
            list(_DEFAULT_ACP_ARGV), path=path, source="default", passthrough=(), omnigent_mcp=True
        )
        found = {"resolved_path": install.copilot_cli_path(path)}
    if named := named_command(COPILOT_ACP_HARNESS):
        found |= {"command": named, "command_source": "env"}
    return startup.model_copy(update=found)


def _configured_terminal() -> dict[str, Any]:
    """What the config sets for the terminal, in the fields that Claude Code and Codex have."""
    from omnigent.config import load_global_config
    from omnigent.harness_startup_config import resolve_harness_config

    entry = resolve_harness_config(load_global_config())[1].get(COPILOT_NATIVE_HARNESS, {})
    args = entry.get("args", [])
    found = {"args": args, "arg_count": len(args), "configured_args": args}
    if command := entry.get("command"):
        found |= {"command": command, "command_source": "config", "configured_command": command}
    return found


def _sdk_startup(env: Mapping[str, str], path: str) -> HarnessStartup:
    """Describe the Copilot SDK runtime: an explicit ``COPILOT_CLI_PATH`` or the SDK default.

    While the SDK is not installed the command is its package name, so the
    page shows what is missing. The SDK downloads its runtime on first use, so
    the default has no resolved executable before that.
    """
    from omnigent.onboarding.copilot_auth import copilot_sdk_installed
    from omnigent.onboarding.copilot_sdk_distribution import COPILOT_SDK_DISTRIBUTION

    if not copilot_sdk_installed():
        # The package's name stands for the command that is not there.
        return _inherited_startup(COPILOT_SDK_DISTRIBUTION, None, "default")
    override = env.get(_SDK_RUNTIME_ENV, "").strip()
    if override:
        return _inherited_startup(override, resolve_executable(override, path), "env")
    return _inherited_startup(COPILOT_SDK_HARNESS, _downloaded_sdk_runtime(), "default")


def _downloaded_sdk_runtime() -> str | None:
    """Return the runtime that the SDK downloaded and starts, or ``None`` before the download."""
    from omnigent.onboarding.fork_copilot_install import copilot_sdk_is_installed

    if not copilot_sdk_is_installed():
        return None
    from copilot._cli_download import get_cached_cli_path

    # The SDK starts the wrapper beside this program; a complete download has both.
    cached = get_cached_cli_path()
    if cached is None:
        return None
    program = Path(cached)
    return str(program.with_name(f"{_SDK_RUNTIME_NAME}{program.suffix}"))


def _inherited_startup(
    command: str, resolved_path: str | None, source: Literal["env", "default"]
) -> HarnessStartup:
    """Describe a launch that has no configured arguments and inherits the environment."""
    from omnigent.host.harness_startup import HarnessEnvironment, HarnessStartup

    return HarnessStartup(
        command=command,
        resolved_path=resolved_path,
        command_source=source,
        arg_count=0,
        args=[],
        configured_args=[],
        environment=HarnessEnvironment(inherit=True, variables={}, unset=[]),
    )


def _supported_harnesses(original: Any, module: Any) -> frozenset[str]:
    return AcpLaunchSettingsHarnesses(original | COPILOT_STARTUP_HARNESSES)


def _describe(original: Callable[[str], HarnessStartup], module: Any) -> Any:
    @functools.wraps(original)
    def describe_harness_startup(harness: str) -> HarnessStartup:
        if harness == COPILOT_ACP_HARNESS:
            from omnigent.onboarding.fork_copilot_install import configured_copilot_cli_agent

            # Configured, it is described like any other ACP agent.
            if configured_copilot_cli_agent() is None:
                return describe_copilot_startup(harness)
        elif not harness.startswith(ACP_HARNESS_PREFIX):
            canonical = module.canonicalize_harness(harness)
            if canonical in (COPILOT_SDK_HARNESS, COPILOT_NATIVE_HARNESS):
                return describe_copilot_startup(canonical)
        return original(harness)

    return describe_harness_startup


register(
    Patch(
        "omnigent.host.harness_startup",
        "SUPPORTED_HARNESSES",
        _supported_harnesses,
        None,
        "let the launch-settings route and host accept the Copilot harnesses",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.host.harness_startup",
        "describe_harness_startup",
        _describe,
        "a929259acf21ccf7",
        "describe Copilot launch settings",
        layer=1,
    )
)
