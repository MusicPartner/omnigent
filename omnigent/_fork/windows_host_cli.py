"""CLI, host daemon, local server and readiness wrappers."""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import sys
from typing import Any

from omnigent._fork.patches import Patch, passthrough, register, replaces_upstream

_POPUP = "omnigent.native.native_cost_popup"
_LOCAL_SERVER = "omnigent.host.local_server"


def _daemon_env(original: Any, module: Any) -> Any:
    def _build_host_daemon_env(*args: Any, **kwargs: Any) -> Any:
        env = original(*args, **kwargs)
        # Detached Windows processes choose the ANSI code page for redirected
        # stdio. Default to UTF-8 unless the user chose a PYTHONUTF8 value.
        if module.IS_WINDOWS:
            env.setdefault("PYTHONUTF8", "1")
        return env

    return _build_host_daemon_env


def _reject_native(original: Any, module: Any) -> Any:
    from omnigent import windows_cli_common

    return windows_cli_common.wrap_reject_native(module, original)


def _dispatch_native_terminal(original: Any, module: Any) -> Any:
    from omnigent import windows_cli_common

    return windows_cli_common.wrap_dispatch_native_terminal(original)


@replaces_upstream
def _attach_local_terminal(original: Any, module: Any) -> Any:
    if sys.platform != "win32":
        return passthrough(original)
    from omnigent import windows_cli_common

    return windows_cli_common.wrap_attach_local_terminal(original)


def _resolve_hook_for_key(original: Any, module: Any) -> Any:
    from omnigent import windows_cli_common

    return windows_cli_common.wrap_resolve_hook_for_key(original)


def _space_store(original: Any, module: Any) -> Any:
    """Refuse the store of a Windows server with spaces on; the migration only reads it."""
    if sys.platform != "win32":
        return passthrough(original)

    @functools.wraps(original)
    def __init__(
        self: Any, storage_location: str, *, read_only: bool = False, **options: Any
    ) -> None:
        import click

        from omnigent.server.feature_flags import Feature, resolve_feature_flags

        if not read_only and resolve_feature_flags().enabled(Feature.SPACES):
            raise click.ClickException(
                "Spaces needs a Linux or macOS server. On Windows, remove `spaces` from "
                "OMNIGENT_FEATURES."
            )
        original(self, storage_location, read_only=read_only, **options)

    return __init__


def _terminate_pid(original: Any, module: Any) -> Any:
    from omnigent.host import windows_local_server

    return windows_local_server.wrap_terminate_pid(module, original)


def _stop_local_server(original: Any, module: Any) -> Any:
    from omnigent.host import windows_local_server

    return windows_local_server.wrap_stop_local_server(original)


def _foreign_listener(original: Any, module: Any) -> Any:
    from omnigent.host import windows_local_server

    return windows_local_server.wrap_foreign_listener_check(module, original)


def _listener_ownership(original: Any, module: Any) -> Any:
    from omnigent.host import windows_local_server

    return windows_local_server.wrap_listener_ownership(module, original)


def _unverifiable_server(original: Any, module: Any) -> Any:
    from omnigent.host import windows_local_server

    return windows_local_server.wrap_unverifiable_server_refusal(module, original)


def _stop_server_and_daemon(original: Any, module: Any) -> Any:
    from omnigent.host import windows_local_server

    return windows_local_server.wrap_stop_local_server_and_daemon(module, original)


def _server_birth(original: Any, module: Any) -> Any:
    from omnigent.host import windows_local_server

    def _windows_server_birth(pid: int, *, created_before: float | None = None) -> float | None:
        return windows_local_server.server_birth(module, pid, created_before=created_before)

    return _windows_server_birth


def _popup_shlex(original: Any, module: Any) -> Any:
    from omnigent.native import windows_cost_popup

    return windows_cost_popup.PopupShlex(original)


def _popup_launcher(original: Any, module: Any) -> Any:
    from omnigent.native import windows_cost_popup

    return windows_cost_popup.wrap_launcher(original)


register(
    Patch(
        "omnigent.cli",
        "_dispatch_native_terminal_harness",
        _dispatch_native_terminal,
        "9713be36220d5e5a",
        "omni run refuses what omni claude and omni codex refuse",
    )
)
register(
    Patch(
        "omnigent.native.native_dispatch",
        "resolve_hook_for_key",
        _resolve_hook_for_key,
        "7c0f7b284f358bd1",
        "omni resume and omni run --resume refuse what omni claude refuses",
    )
)
register(
    Patch(
        "omnigent.harnesses.claude_native.main",
        "attach_local_terminal",
        _attach_local_terminal,
        "41906a32bc05accc",
        "refuse a console attach over the network, which needs termios",
    )
)
register(
    Patch(
        "omnigent.stores.space_store.local",
        "LocalSpaceStore.__init__",
        _space_store,
        "d6507db131d95469",
        "spaces are not supported on a Windows server",
    )
)
register(
    Patch(
        "omnigent.cli",
        "_stop_local_server_and_daemon",
        _stop_server_and_daemon,
        "2350668e8c24e38e",
        "raise a Windows daemon's failed stop after the server cleanup finished",
    )
)
register(
    Patch(
        "omnigent.cli",
        "_build_host_daemon_env",
        _daemon_env,
        "a9825c9e2fd97f7c",
        "default detached Windows daemons to UTF-8 stdio",
    )
)
register(
    Patch(
        "omnigent.cli_common",
        "reject_native_on_windows",
        _reject_native,
        "657094ee8ffb3f9b",
        "allow native harness commands on Windows when psmux and the gate allow",
    )
)
register(
    Patch(
        _LOCAL_SERVER,
        "_terminate_pid",
        _terminate_pid,
        "c092252bc696605c",
        "stop a verified local server process tree on Windows",
    )
)
register(
    Patch(
        _LOCAL_SERVER,
        "stop_local_omnigent_server",
        _stop_local_server,
        "72fce684dca16d62",
        "pin the pidfile-tracked server to the pidfile age on Windows",
    )
)
register(
    Patch(
        _LOCAL_SERVER,
        "local_url_has_foreign_listener",
        _foreign_listener,
        "c87d9627b813c25a",
        "read the owner of a local server's listener on Windows",
    )
)
register(
    Patch(
        _LOCAL_SERVER,
        "_listener_ownership",
        _listener_ownership,
        "e5510075317b3229",
        "do not reuse a recorded port that another Windows account listens on",
    )
)
register(
    Patch(
        _LOCAL_SERVER,
        "_raise_if_recorded_server_unverifiable",
        _unverifiable_server,
        "7389e34d4abaa5ac",
        "a program that got the pid of a dead server does not stop a new one on Windows",
    )
)
register(
    Patch(
        _LOCAL_SERVER,
        "_windows_server_birth",
        _server_birth,
        None,
        "expose the Windows server ownership check",
        create=True,
    )
)
register(
    Patch(
        _POPUP,
        "shlex",
        _popup_shlex,
        None,
        "route popup command serialization through the platform shell consumer",
    )
)
for _name, _fingerprint in (
    ("launch_cost_popup", "4a9dbadd535e8293"),
    ("launch_blocked_notice", "ef6e16c8bd137f6f"),
):
    register(
        Patch(
            _POPUP,
            _name,
            _popup_launcher,
            _fingerprint,
            "skip the Windows popup when pwsh is unavailable",
        )
    )


def _host_list_dir(original: Any, module: Any) -> Any:
    from omnigent.host.host_listing import wrap_handle_list_dir

    return wrap_handle_list_dir(module, original)


def _host_paginate_list_dir(original: Any, module: Any) -> Any:
    from omnigent.host.host_listing import wrap_paginate_list_dir

    return wrap_paginate_list_dir(original)


def _host_saved_flags(original: Any, module: Any) -> Any:
    from omnigent.host.windows_saved_flags import wrap_host_callback

    return wrap_host_callback(original)


register(
    Patch(
        "omnigent.cli",
        "host",
        _host_saved_flags,
        None,
        "a host started from an old terminal uses the saved release flags",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._handle_list_dir",
        _host_list_dir,
        "51fa77d9571a840d",
        "list the host's drives for the folder browser's root on Windows and "
        "return native entry paths",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "_paginate_list_dir",
        _host_paginate_list_dir,
        "aabc00dace967b71",
        "leave out junctions Windows lists but refuses to open",
    )
)
