"""Wrappers for spec, server, runtime and small native modules."""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
from typing import Any

from omnigent._fork.patches import Patch, register, replaces_upstream
from omnigent._fork.server_app import ServerPart, register_server_part

_RUNNER_TRANSPORT = "omnigent.server._runner_transport"
_RUNNER_TRANSPORT_EXPORTS = (
    "RUNNER_TCP_BASE_URL_ENV",
    "RUNNER_UDS_PATH_ENV",
    "build_runner_transport",
    "build_runner_transport_from_env",
    "build_tcp_runner",
    "runner_transport_env_configured",
)


@replaces_upstream
def _tool_observer_hook_settings(original: Any, module: Any) -> Any:
    from omnigent.native.windows_tool_observer import with_command_formatter

    return with_command_formatter(original)


def _model_auth_provenance(original: Any, module: Any) -> Any:
    from omnigent.inner.windows_model_auth import wrap_validate_provenance_chain

    return wrap_validate_provenance_chain(original)


def _private_tokens_file(original: Any, module: Any) -> Any:
    from omnigent import windows_auth_tokens

    return windows_auth_tokens.wrap_write_tokens_file(original)


def _catalog_is_stale(original: Any, module: Any) -> Any:
    from omnigent.models import windows_catalog_store

    return windows_catalog_store.wrap_catalog_is_stale(module, original)


def _catalog_write_once(original: Any, module: Any) -> Any:
    from omnigent.models import windows_catalog_store

    return windows_catalog_store.wrap_write_catalog(module, original)


def _select_runner_transport(server: Any, app: Any, stores: Any) -> None:
    """Give the runner router the local runner transport the environment configures."""
    from omnigent.server import windows_runner_transport

    windows_runner_transport.select_local_runner_transport(stores.runner_router)


def _override_runner_ws_factory(runner_router: Any) -> None:
    from omnigent.server import windows_runner_transport

    windows_runner_transport.override_runner_ws_factory(runner_router)


register_server_part(
    ServerPart(
        "local runner transport",
        10,
        install=_select_runner_transport,
        override_runner_ws_factory=_override_runner_ws_factory,
    )
)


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
register(
    Patch(
        "omnigent.inner.model_auth",
        "_validate_provenance_chain",
        _model_auth_provenance,
        "46d8fcc522a4712f",
        "refuse credential helpers whose ownership cannot be checked without POSIX user ids",
    )
)
register(
    Patch(
        "omnigent.cli_auth",
        "_write_tokens_file",
        _private_tokens_file,
        "97a4ad0c199615eb",
        "store login tokens with an owner-only DACL; chmod changes no Windows ACL",
    )
)
register(
    Patch(
        "omnigent.models.model_catalog_store",
        "catalog_is_stale",
        _catalog_is_stale,
        "5b5311ee5d95ae3c",
        "re-probe an empty model catalog after a minute instead of serving it for an hour",
    )
)
register(
    Patch(
        "omnigent.models.model_catalog_store",
        "write_catalog",
        _catalog_write_once,
        "3bc7c51923845122",
        "create the catalog temp file once; Windows mkstemp retries access-denied names forever",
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


def _runner_required_is_offline(original: Any, module: Any) -> Any:
    """Repository git runs only in the session's runner: answer as when it is offline (503)."""

    @functools.wraps(original)
    async def read_workspace_from_host(**kwargs: Any) -> Any:
        try:
            return await original(**kwargs)
        except module.HostFsError as exc:
            if exc.code == "runner_required":
                raise module.HostFsUnavailableError(exc.message) from exc
            raise

    return read_workspace_from_host


register(
    Patch(
        "omnigent.server.routes._host_filesystem",
        "read_workspace_from_host",
        _runner_required_is_offline,
        "5dc3bbad68c130c6",
        "treat a host read that needs the session's runner as a runner that is offline",
    )
)


def _create_dir_under_file(original: Any, module: Any) -> Any:
    from omnigent.host.windows_create_dir import wrap_handle_create_dir

    return wrap_handle_create_dir(original)


register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._handle_create_dir",
        _create_dir_under_file,
        "40550d1d8ed7b897",
        "report a file in the parent path as on POSIX (Windows raises path-not-found)",
    )
)


def _workspace_socket(original: Any, module: Any) -> Any:
    from omnigent.host.windows_sockets import wrap_bind_workspace_socket

    return wrap_bind_workspace_socket(module, original)


register(
    Patch(
        "omnigent.host.workspace_binding",
        "bind_workspace_socket",
        _workspace_socket,
        "c5f2db65343a8f51",
        "one INFO line on a host without Unix sockets instead of a warning with a traceback",
    )
)


def _runner_env_path_refresh(original: Any, module: Any) -> Any:
    from omnigent.host.windows_path_refresh import wrap_build_runner_env

    return wrap_build_runner_env(original)


register(
    Patch(
        "omnigent.host.connect",
        "_build_runner_env",
        _runner_env_path_refresh,
        "f72b00d6ee672150",
        "give new runners the current User and Machine PATH (tools installed after host start)",
        layer=1,
    )
)
