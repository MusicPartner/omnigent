"""CLI, host daemon, local server and readiness wrappers."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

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


def _antigravity_launch(original: Any, module: Any) -> Any:
    from omnigent import windows_cli_common

    return windows_cli_common.wrap_antigravity_launch(module, original)


def _psmux_supported(original: Any, module: Any) -> Any:
    # Imported per call: every `omni` command loads this module, few need the terminal code.
    def native_terminal_supported() -> bool:
        from omnigent.terminals import psmux

        return psmux.native_terminal_supported()

    return native_terminal_supported


def _terminate_pid(original: Any, module: Any) -> Any:
    from omnigent.host import windows_local_server

    return windows_local_server.wrap_terminate_pid(module, original)


def _stop_local_server(original: Any, module: Any) -> Any:
    from omnigent.host import windows_local_server

    return windows_local_server.wrap_stop_local_server(original)


def _stop_server_and_daemon(original: Any, module: Any) -> Any:
    from omnigent.host import windows_local_server

    return windows_local_server.wrap_stop_local_server_and_daemon(module, original)


def _server_birth(original: Any, module: Any) -> Any:
    from omnigent.host import windows_local_server

    def _windows_server_birth(pid: int, *, created_before: float | None = None) -> float | None:
        return windows_local_server.server_birth(module, pid, created_before=created_before)

    return _windows_server_birth


def _popup_is_windows(original: Any, module: Any) -> bool:
    from omnigent._platform import IS_WINDOWS

    return IS_WINDOWS


def _popup_shutil(original: Any, module: Any) -> Any:
    import shutil

    return shutil


def _popup_shell_join(original: Any, module: Any) -> Any:
    from omnigent.native.shell import shell_join

    return shell_join


def _popup_shlex(original: Any, module: Any) -> Any:
    from omnigent.native import windows_cost_popup

    return windows_cost_popup.PopupShlex(vars(module), original)


def _popup_launcher(original: Any, module: Any) -> Any:
    from omnigent.native import windows_cost_popup

    return windows_cost_popup.wrap_launcher(vars(module), original)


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
        "4f2c833afbbc2b30",
        "default detached Windows daemons to UTF-8 stdio",
    )
)
register(
    Patch(
        "omnigent.cli_common",
        "native_terminal_supported",
        _psmux_supported,
        None,
        "expose the psmux probe the native gate reads",
        create=True,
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
        "omnigent.harnesses.antigravity_native.main",
        "run_antigravity_native",
        _antigravity_launch,
        "fb335bf585a92c58",
        "refuse the console attach on Windows before a session exists",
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
        "bd3ed3cf7cb62af5",
        "pin the pidfile-tracked server to the pidfile age on Windows",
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
for _name, _factory, _why in (
    ("IS_WINDOWS", _popup_is_windows, "expose the platform flag the popup helpers read"),
    ("shutil", _popup_shutil, "expose shutil for the pwsh lookup"),
    ("shell_join", _popup_shell_join, "expose the shell serializer for popup commands"),
):
    register(Patch(_POPUP, _name, _factory, None, _why, create=True))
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
    ("launch_cost_popup", "ede84685243b447e"),
    ("launch_blocked_notice", "a57dcbb71417ddd4"),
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
