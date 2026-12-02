"""Wrappers for spec, server, runtime and small native modules."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_RUNNER_TRANSPORT = "omnigent.server._runner_transport"
_RUNNER_TRANSPORT_EXPORTS = (
    "RUNNER_TCP_BASE_URL_ENV",
    "RUNNER_UDS_PATH_ENV",
    "build_runner_transport",
    "build_runner_transport_from_env",
    "build_tcp_runner",
    "runner_transport_env_configured",
)


def _tool_observer_hook_settings(original: Any, module: Any) -> Any:
    from omnigent.native.windows_tool_observer import with_command_formatter

    return with_command_formatter(original)


def _runner_transport_export(name: str) -> Any:
    def export(original: Any, module: Any) -> Any:
        from omnigent.server import windows_runner_transport

        return getattr(windows_runner_transport, name)

    return export


register(
    Patch(
        "omnigent.native.tool_observer_hook",
        "hook_settings",
        _tool_observer_hook_settings,
        "98d14c4c0a09c1a1",
        "add the Windows command formatter to the shared observer hook settings",
    )
)
for _name in _RUNNER_TRANSPORT_EXPORTS:
    register(
        Patch(
            _RUNNER_TRANSPORT,
            _name,
            _runner_transport_export(_name),
            None,
            "re-export the env-selected local runner transport",
            create=True,
        )
    )
