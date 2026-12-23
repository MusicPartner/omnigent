"""Launch settings of the ACP agents a host knows: what they report and which names pass."""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import os
import re
import shutil
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Literal

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from pydantic import SerializerFunctionWrapHandler

    from omnigent.host.harness_startup import HarnessStartup

ACP_HARNESS_PREFIX = "acp:"
VALUE_NOT_SHOWN = "(value not shown)"
ACP_OMNIGENT_MCP_SERVER = "omnigent"
# What ``slugify`` can produce, bounded so a host cannot mint absurd names.
_SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MAX_SLUG_LENGTH = 48
_UNSUPPORTED_MESSAGE = "launch settings are not reported for this harness"


def is_acp_slug(slug: str) -> bool:
    return len(slug) <= _MAX_SLUG_LENGTH and _SLUG_PATTERN.fullmatch(slug) is not None


class AcpLaunchSettingsHarnesses(frozenset[str]):
    """``SUPPORTED_HARNESSES`` that also accepts the builtin ACP CLIs and ``acp:<slug>``.

    The host owns the agent config, so a slug that only this server lacks passes on shape.
    """

    def __contains__(self, harness: object) -> bool:
        if isinstance(harness, str) and harness.startswith(ACP_HARNESS_PREFIX):
            return is_acp_slug(harness.removeprefix(ACP_HARNESS_PREFIX))
        from omnigent.acp_cli_harnesses import ACP_CLI_HARNESSES

        return super().__contains__(harness) or harness in ACP_CLI_HARNESSES


def _startup_model(original: Any, module: Any) -> Any:
    # Imported here: fork modules load with every `import omnigent`, also without site-packages.
    from pydantic import model_serializer

    class HarnessStartup(original):
        session_mcp_servers: list[str] | None = None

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


def runner_env() -> Mapping[str, str]:
    from omnigent.host.connect import _build_runner_env

    return _build_runner_env(
        os.environ, server_url="", runner_id="", binding_token="", workspace="", parent_pid=0
    )


def describe_acp_startup(
    argv: list[str],
    *,
    path: str,
    source: Literal["config", "default"],
    passthrough: tuple[str, ...],
    omnigent_mcp: bool,
) -> HarnessStartup:
    from omnigent.host.harness_startup import HarnessEnvironment, HarnessStartup
    from omnigent.inner._acp_omnigent_mcp import _mcp_enabled

    command, args = argv[0], argv[1:]
    return HarnessStartup(
        command=command,
        resolved_path=resolve_executable(command, path),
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


def resolve_executable(command: str, path: str) -> str | None:
    """Return the absolute executable for *command*, using the same ladder as the native CLIs."""
    from omnigent._platform import resolve_cli_binary

    return resolve_cli_binary(command, which=lambda name: shutil.which(name, path=path))


def _describe(original: Callable[[str], HarnessStartup], module: Any) -> Any:
    @functools.wraps(original)
    def describe_harness_startup(harness: str) -> HarnessStartup:
        from omnigent.acp_cli_harnesses import ACP_CLI_HARNESSES

        if harness.startswith(ACP_HARNESS_PREFIX):
            from omnigent import _platform
            from omnigent.native.shell import split_command
            from omnigent.onboarding.acp_auth import resolve_acp_agent

            slug = harness.removeprefix(ACP_HARNESS_PREFIX)
            row = resolve_acp_agent(slug) if slug else None
            argv = split_command(row.command, windows=_platform.IS_WINDOWS) if row else []
            if row is None or not argv:
                raise ValueError(_UNSUPPORTED_MESSAGE)
            source: Literal["config", "default"] = "config"
        else:
            harness = module.canonicalize_harness(harness) or harness
            if harness not in ACP_CLI_HARNESSES:
                return original(harness)
            row = ACP_CLI_HARNESSES[harness]
            argv = [row.binary, *row.args]
            source = "default"
        return describe_acp_startup(
            argv,
            path=runner_env().get("PATH", os.defpath),
            source=source,
            passthrough=row.env_passthrough,
            omnigent_mcp=row.omnigent_mcp,
        )

    return describe_harness_startup


def _route_canonicalize(original: Callable[[str], str | None], _module: Any) -> Any:
    """Keep ``acp:<slug>`` intact: canonicalization would collapse it to ``acp``."""

    @functools.wraps(original)
    def canonicalize_harness(harness: str) -> str | None:
        if harness.startswith(ACP_HARNESS_PREFIX):
            return harness
        return original(harness)

    return canonicalize_harness


def _acp_model_options(original: Any, _module: Any) -> Any:
    from omnigent.inner import acp_models

    return acp_models.wrap_handle_model_options(original)


register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._handle_model_options",
        _acp_model_options,
        "b35c480cb74c3a90",
        "list the models an acp:<slug> agent advertises instead of failing as unsupported",
    )
)
register(
    Patch(
        "omnigent.server.routes.harness_startup",
        "canonicalize_harness",
        _route_canonicalize,
        "bbe3e3fff437b4e0",
        "keep the acp:<slug> agent slug through the launch-settings route",
    )
)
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
        "309c1da87ac52edd",
        "withhold configured ACP arguments from startup reports",
    )
)
register(
    Patch(
        "omnigent.host.harness_startup",
        "SUPPORTED_HARNESSES",
        lambda original, _module: AcpLaunchSettingsHarnesses(original),
        None,
        "let the launch-settings route and host accept any ACP agent",
    )
)
register(
    Patch(
        "omnigent.host.harness_startup",
        "describe_harness_startup",
        _describe,
        "a929259acf21ccf7",
        "describe ACP launch settings",
    )
)
