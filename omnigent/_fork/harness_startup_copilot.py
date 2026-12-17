"""Host launch settings for the Copilot SDK and Copilot CLI (ACP) harnesses.

Upstream reports launch settings for the native CLIs only. This leaf answers for
``copilot`` (what the SDK runs) and ``acp:copilot-cli`` (the ``acp.agents`` entry),
and passes every other harness through to upstream.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import os
import shutil
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.host.harness_startup import HarnessStartup

COPILOT_SDK_HARNESS = "copilot"
COPILOT_ACP_HARNESS = "acp:copilot-cli"
COPILOT_STARTUP_HARNESSES = frozenset({COPILOT_SDK_HARNESS, COPILOT_ACP_HARNESS})

_ACP_SLUG = "copilot-cli"
_DEFAULT_ACP_ARGV = ("copilot", "--acp")
# The SDK package's name; reported as the command while the SDK is not installed.
_SDK_DISTRIBUTION = "microsoft-copilot-sdk"
_SDK_RUNTIME_ENV = "COPILOT_CLI_PATH"
# Shown in place of a passed-through variable's value, which the host never reports.
_VALUE_HIDDEN = "(value not shown)"


def describe_copilot_startup(harness: str) -> HarnessStartup:
    """Describe the launch of a Copilot harness on this host, reading the runner's environment.

    :param harness: ``copilot`` or ``acp:copilot-cli``.
    :returns: Command, resolved executable, source, arguments and environment names.
    """
    from omnigent.host.connect import _build_runner_env

    env = _build_runner_env(
        os.environ, server_url="", runner_id="", binding_token="", workspace="", parent_pid=0
    )
    path = env.get("PATH", os.defpath)
    if harness == COPILOT_ACP_HARNESS:
        return _acp_startup(path)
    return _sdk_startup(env, path)


def _acp_startup(path: str) -> HarnessStartup:
    """Describe the Copilot CLI agent: the configured ``acp.agents`` entry or the default argv.

    Only names of passed-through variables are reported; the ACP spawn env is
    deny-by-default, so every other inherited variable is cleared.
    """
    from omnigent import _platform
    from omnigent.host.harness_startup import (
        ACP_OMNIGENT_MCP_SERVER,
        HarnessEnvironment,
        HarnessStartup,
    )
    from omnigent.native.shell import split_command
    from omnigent.onboarding.acp_auth import resolve_acp_agent

    entry = resolve_acp_agent(_ACP_SLUG)
    # The executor offers Omnigent's relay unless the entry opts out, and so does a default launch.
    omnigent_mcp = True
    if entry is None:
        argv = list(_DEFAULT_ACP_ARGV)
        source = "default"
        configured_command = None
        configured_args = None
        passthrough: tuple[str, ...] = ()
    else:
        argv = split_command(entry.command, windows=_platform.IS_WINDOWS)
        source = "config"
        configured_command = entry.command
        configured_args = argv[1:]
        passthrough = entry.env_passthrough
        omnigent_mcp = entry.omnigent_mcp
    command, args = argv[0], argv[1:]
    return HarnessStartup(
        command=command,
        resolved_path=_resolve_executable(command, path),
        command_source=source,
        arg_count=len(args),
        args=args,
        configured_command=configured_command,
        configured_args=configured_args,
        environment=HarnessEnvironment(
            inherit=False,
            variables=dict.fromkeys(passthrough, _VALUE_HIDDEN),
            unset=[],
        ),
        session_mcp_servers=[ACP_OMNIGENT_MCP_SERVER] if omnigent_mcp else [],
    )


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
            resolved_path=_resolve_executable(override, path),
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


def _resolve_executable(command: str, path: str) -> str | None:
    """Return the absolute executable for *command*, using the same ladder as the native CLIs."""
    from omnigent._platform import resolve_cli_binary

    return resolve_cli_binary(command, which=lambda name: shutil.which(name, path=path))


def _supported_harnesses(original: Any, module: Any) -> frozenset[str]:
    """Let the server route accept the Copilot harnesses alongside the native CLIs."""
    return frozenset(original) | COPILOT_STARTUP_HARNESSES


def _describe(original: Callable[[str], HarnessStartup], module: Any) -> Any:
    @functools.wraps(original)
    def describe_harness_startup(harness: str) -> HarnessStartup:
        if harness in COPILOT_STARTUP_HARNESSES:
            return describe_copilot_startup(harness)
        return original(harness)

    return describe_harness_startup


def _route_canonicalize(original: Callable[[str], str | None], module: Any) -> Any:
    """Keep ``acp:copilot-cli`` intact: canonicalization would drop its agent slug."""

    @functools.wraps(original)
    def canonicalize_harness(harness: str) -> str | None:
        if harness in COPILOT_STARTUP_HARNESSES:
            return harness
        return original(harness)

    return canonicalize_harness


register(
    Patch(
        "omnigent.host.harness_startup",
        "SUPPORTED_HARNESSES",
        _supported_harnesses,
        None,
        "let the launch-settings route and host accept the Copilot harnesses",
    )
)
register(
    Patch(
        "omnigent.host.harness_startup",
        "describe_harness_startup",
        _describe,
        "7050e5ff0e8328a9",
        "describe Copilot launch settings instead of raising for the Copilot harnesses",
    )
)
register(
    Patch(
        "omnigent.server.routes.harness_startup",
        "canonicalize_harness",
        _route_canonicalize,
        "bbe3e3fff437b4e0",
        "keep the acp:copilot-cli agent slug through the launch-settings route",
    )
)
