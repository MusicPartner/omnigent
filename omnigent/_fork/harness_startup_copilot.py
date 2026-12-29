"""Host launch settings of the Copilot SDK and of a Copilot CLI nobody configured."""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import os
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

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
COPILOT_STARTUP_HARNESSES = frozenset({COPILOT_SDK_HARNESS, COPILOT_ACP_HARNESS})

_DEFAULT_ACP_ARGV = (COPILOT_CLI.program, *COPILOT_CLI.args)
# The SDK package's name; reported as the command while the SDK is not installed.
_SDK_DISTRIBUTION = "microsoft-copilot-sdk"
_SDK_RUNTIME_ENV = "COPILOT_CLI_PATH"


def describe_copilot_startup(harness: str) -> HarnessStartup:
    """Describe the launch of a Copilot harness on this host, reading the runner's environment.

    :param harness: ``copilot`` or ``acp:copilot-cli``.
    :returns: Command, resolved executable, source, arguments and environment names.
    """
    env = runner_env()
    path = env.get("PATH", os.defpath)
    if harness == COPILOT_SDK_HARNESS:
        return _sdk_startup(env, path)
    from omnigent.onboarding.fork_copilot_install import copilot_cli_path
    from omnigent.onboarding.fork_harness_state import named_command

    startup = describe_acp_startup(
        list(_DEFAULT_ACP_ARGV), path=path, source="default", passthrough=(), omnigent_mcp=True
    )
    found: dict[str, str | None] = {"resolved_path": copilot_cli_path(path)}
    if named := named_command(COPILOT_ACP_HARNESS):
        found |= {"command": named, "command_source": "env"}
    return startup.model_copy(update=found)


def _sdk_startup(env: Mapping[str, str], path: str) -> HarnessStartup:
    """Describe the Copilot SDK runtime: an explicit ``COPILOT_CLI_PATH`` or the SDK default.

    While the SDK is not installed the command is its package name, so the
    page shows what is missing. The SDK downloads its runtime on first use, so
    the default has no resolved executable yet.
    """
    from omnigent.host.harness_startup import HarnessEnvironment, HarnessStartup
    from omnigent.onboarding.copilot_auth import copilot_sdk_installed

    inherited = HarnessEnvironment(inherit=True, variables={}, unset=[])
    if not copilot_sdk_installed():
        return HarnessStartup(
            command=_SDK_DISTRIBUTION,
            resolved_path=None,
            command_source="default",
            arg_count=0,
            args=[],
            environment=inherited,
        )
    override = env.get(_SDK_RUNTIME_ENV, "").strip()
    if override:
        return HarnessStartup(
            command=override,
            resolved_path=resolve_executable(override, path),
            command_source="env",
            arg_count=0,
            args=[],
            environment=inherited,
        )
    return HarnessStartup(
        command=COPILOT_SDK_HARNESS,
        resolved_path=None,
        command_source="default",
        arg_count=0,
        args=[],
        environment=inherited,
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
        elif (
            not harness.startswith(ACP_HARNESS_PREFIX)
            and module.canonicalize_harness(harness) == COPILOT_SDK_HARNESS
        ):
            return describe_copilot_startup(COPILOT_SDK_HARNESS)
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
