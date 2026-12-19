"""Host launch settings for ACP agents and the Copilot SDK."""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import os
import shutil
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Literal

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from pydantic import SerializerFunctionWrapHandler

    from omnigent.host.harness_startup import HarnessStartup

COPILOT_SDK_HARNESS = "copilot"
COPILOT_ACP_HARNESS = "acp:copilot-cli"
COPILOT_STARTUP_HARNESSES = frozenset({COPILOT_SDK_HARNESS, COPILOT_ACP_HARNESS})

_UNSUPPORTED_MESSAGE = "launch settings are not reported for this harness"
_DEFAULT_ACP_ARGV = ("copilot", "--acp")
# The SDK package's name; reported as the command while the SDK is not installed.
_SDK_DISTRIBUTION = "microsoft-copilot-sdk"
_SDK_RUNTIME_ENV = "COPILOT_CLI_PATH"


def launch_settings_supported(harness: str) -> bool:
    from omnigent.acp_cli_harnesses import ACP_CLI_HARNESSES
    from omnigent.host.harness_startup import (
        ACP_HARNESS_PREFIX,
        SUPPORTED_HARNESSES,
        canonicalize_harness,
    )

    if harness.startswith(ACP_HARNESS_PREFIX):
        from omnigent.onboarding.acp_auth import resolve_acp_agent

        slug = harness.removeprefix(ACP_HARNESS_PREFIX)
        return harness in SUPPORTED_HARNESSES or (
            bool(slug) and resolve_acp_agent(slug) is not None
        )
    harness = canonicalize_harness(harness) or harness
    return harness in SUPPORTED_HARNESSES or harness in ACP_CLI_HARNESSES


def _startup_model(original: Any, module: Any) -> Any:
    # Imported here: fork modules load with every `import omnigent`, also without site-packages.
    from pydantic import model_serializer

    class HarnessStartup(original):
        @model_serializer(mode="wrap")
        def _omit_unreported_fields(
            self, handler: SerializerFunctionWrapHandler
        ) -> dict[str, Any]:
            data = handler(self)
            if self.session_mcp_servers is None:
                data.pop("session_mcp_servers", None)
            elif self.command_source == "config":
                for key in ("args", "configured_args", "configured_command"):
                    data.pop(key, None)
            return data

    return HarnessStartup


def _runner_env() -> Mapping[str, str]:
    from omnigent.host.connect import _build_runner_env

    return _build_runner_env(
        os.environ, server_url="", runner_id="", binding_token="", workspace="", parent_pid=0
    )


def describe_copilot_startup(harness: str) -> HarnessStartup:
    """Describe the launch of a Copilot harness on this host, reading the runner's environment.

    :param harness: ``copilot`` or ``acp:copilot-cli``.
    :returns: Command, resolved executable, source, arguments and environment names.
    """
    env = _runner_env()
    path = env.get("PATH", os.defpath)
    if harness == COPILOT_SDK_HARNESS:
        return _sdk_startup(env, path)
    return _acp_startup(
        list(_DEFAULT_ACP_ARGV), path=path, source="default", passthrough=(), omnigent_mcp=True
    )


def _acp_startup(
    argv: list[str],
    *,
    path: str,
    source: Literal["config", "default"],
    passthrough: tuple[str, ...],
    omnigent_mcp: bool,
) -> HarnessStartup:
    from omnigent.host.harness_startup import (
        ACP_OMNIGENT_MCP_SERVER,
        VALUE_NOT_SHOWN,
        HarnessEnvironment,
        HarnessStartup,
    )
    from omnigent.inner._acp_omnigent_mcp import _mcp_enabled

    command, args = argv[0], argv[1:]
    return HarnessStartup(
        command=command,
        resolved_path=_resolve_executable(command, path),
        command_source=source,
        arg_count=len(args),
        args=args if source == "default" else None,
        environment=HarnessEnvironment(
            inherit=False,
            variables=dict.fromkeys(passthrough, VALUE_NOT_SHOWN),
            unset=[],
        ),
        session_mcp_servers=[ACP_OMNIGENT_MCP_SERVER] if omnigent_mcp and _mcp_enabled() else [],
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
        from omnigent.acp_cli_harnesses import ACP_CLI_HARNESSES
        from omnigent.host.harness_startup import ACP_HARNESS_PREFIX, canonicalize_harness

        if not harness.startswith(ACP_HARNESS_PREFIX):
            harness = canonicalize_harness(harness) or harness
        if harness == COPILOT_SDK_HARNESS:
            return describe_copilot_startup(harness)
        if harness in ACP_CLI_HARNESSES:
            row = ACP_CLI_HARNESSES[harness]
            argv = [row.binary, *row.args]
            source = "default"
        elif harness.startswith(ACP_HARNESS_PREFIX):
            from omnigent import _platform
            from omnigent.native.shell import split_command
            from omnigent.onboarding.acp_auth import resolve_acp_agent

            slug = harness.removeprefix(ACP_HARNESS_PREFIX)
            row = resolve_acp_agent(slug) if slug else None
            if row is None and harness == COPILOT_ACP_HARNESS:
                return describe_copilot_startup(harness)
            if row is None:
                raise ValueError(_UNSUPPORTED_MESSAGE)
            argv = split_command(row.command, windows=_platform.IS_WINDOWS)
            if not argv:
                raise ValueError(_UNSUPPORTED_MESSAGE)
            source = "config"
        else:
            return original(harness)
        env = _runner_env()
        return _acp_startup(
            argv,
            path=env.get("PATH", os.defpath),
            source=source,
            passthrough=row.env_passthrough,
            omnigent_mcp=row.omnigent_mcp,
        )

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
        "omnigent.host.connect",
        "_RUNNER_ENV_ALLOWLIST",
        lambda original, _module: original | {"OMNIGENT_ACP_MCP"},
        None,
        "forward the global ACP relay switch to bound runners",
    )
)
register(
    Patch(
        "omnigent.host.harness_startup",
        "HarnessStartup",
        _startup_model,
        "a64c8476dfd355b5",
        "withhold configured ACP arguments from startup reports",
    )
)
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
        "a929259acf21ccf7",
        "describe ACP and Copilot SDK launch settings",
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

register(
    Patch(
        "omnigent.host.harness_startup",
        "launch_settings_supported",
        lambda _original, _module: launch_settings_supported,
        None,
        "accept native, builtin and configured ACP launch settings",
        create=True,
    )
)
