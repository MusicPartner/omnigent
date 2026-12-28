"""Runner, orchestration and terminal transport wrappers."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register, replaces_upstream

_WS_COMMON = "omnigent.terminals.ws_common"
_ORCHESTRATION = "omnigent.runner.native.orchestration"
_INTERRUPT = "omnigent.runner.native.interrupt"


def _ws_common_asyncio(original: Any, module: Any) -> Any:
    from omnigent._fork.mux_proxies import _host_mux_is_windows
    from omnigent.native import windows_mux_shim

    # The same flag as mux_program(), so the argv head and this rewrite always agree.
    return windows_mux_shim.proxy_asyncio(original, _host_mux_is_windows)


def _stop(original: Any, module: Any) -> Any:
    from omnigent.runner.native import windows_interrupt

    return windows_interrupt.wrap_stop(original, module)


def _handle_loop_exception(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_entry

    return windows_entry.wrap_handle_loop_exception(original, module)


def _entry_wrapper(name: str) -> Any:
    def factory(original: Any, module: Any) -> Any:
        from omnigent.runner import windows_entry

        return getattr(windows_entry, name)(original, is_windows=lambda: bool(module.IS_WINDOWS))

    return factory


@replaces_upstream
def _checked_tunnel(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_server_port

    return windows_server_port.wrap_targets_recorded_local_server(original, module)


def _named_refusal(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_server_port

    return windows_server_port.wrap_local_listener_is_foreign(original)


def _checked_callbacks(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_server_port

    return windows_server_port.wrap_async_auth_flow(original)


def _windows_agent_bundle(name: str) -> Any:
    def factory(original: Any, module: Any) -> Any:
        import functools

        @functools.wraps(original)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            from omnigent._platform import IS_WINDOWS

            if IS_WINDOWS:
                from omnigent.runner import windows_agent_bundle

                return getattr(windows_agent_bundle, name)(*args, **kwargs)
            return original(*args, **kwargs)

        return wrapper

    return factory


def _delete_bridge_dirs(original: Any, module: Any) -> Any:
    from omnigent.native import windows_bridge_cleanup

    return windows_bridge_cleanup.wrap_delete_native_bridge_dirs(original, module)


register(
    Patch(
        _WS_COMMON,
        "asyncio",
        _ws_common_asyncio,
        None,
        "spawn the host multiplexer where the source says tmux",
    )
)
register(
    Patch(
        _ORCHESTRATION,
        "_delete_native_bridge_dirs",
        _delete_bridge_dirs,
        "866519a55cf40636",
        "keep removing Codex bridge directories a closing codex still holds open",
    )
)
register(
    Patch(
        _INTERRUPT,
        "NativeInterruptRunner.stop",
        _stop,
        "63ad9e24bf087b87",
        "confirm Codex-native teardown before reporting a stop",
    )
)
register(
    Patch(
        "omnigent.runner._entry",
        "_handle_loop_exception",
        _handle_loop_exception,
        "5c81b1b8de0f1f52",
        "log the proactor's close-time ConnectionResetError as teardown, not a failure",
    )
)
register(
    Patch(
        "omnigent.runner.transports.ws_tunnel.serve",
        "_targets_recorded_local_server",
        _checked_tunnel,
        "3ca769de0ca450b7",
        "check who listens before the tunnel to the local server sends its login on Windows",
    )
)
register(
    Patch(
        "omnigent.runner.transports.ws_tunnel.serve",
        "_local_listener_is_foreign",
        _named_refusal,
        "ffce894e53a468bb",
        "log that the local server is not running when nothing listens on its port on Windows",
    )
)
register(
    Patch(
        "omnigent.runner._entry",
        "_RunnerDatabricksAuth.async_auth_flow",
        _checked_callbacks,
        "ef3a1ac14bb535df",
        "check who listens before a callback to the local server sends its login on Windows",
    )
)
for _attr, _leaf, _fingerprint, _reason in (
    (
        "_parent_is_orphaned",
        "with_resilient_parent_probe",
        "5a4827d4038c9b42",
        "keep the parent-death watcher alive when its liveness probe fails",
    ),
    (
        "_run_parent_death_killer",
        "with_windows_parent_death_cleanup",
        "0b1e43bf327acabf",
        "kill the runner's children before the parent-death hard exit",
    ),
    (
        "_install_signal_handlers",
        "with_windows_shutdown_listener",
        "392a105d161915e8",
        "request graceful shutdown from console signals and the host's shutdown event",
    ),
):
    register(Patch("omnigent.runner._entry", _attr, _entry_wrapper(_leaf), _fingerprint, _reason))
for _attr, _leaf, _fingerprint in (
    ("_bundle_local_agent_source", "bundle_local_agent_source", "ea338fb0acb8780d"),
    ("_scan_local_agent_configs", "scan_local_agent_configs", "c1e525060e9e1db4"),
):
    register(
        Patch(
            "omnigent.runner.tool_dispatch",
            _attr,
            _windows_agent_bundle(_leaf),
            _fingerprint,
            "walk local agent configs without dir_fd, still refusing links and junctions",
        )
    )


def _write_advertisement(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_subagent_routing

    return windows_subagent_routing.wrap_write_advertisement(module, original)


register(
    Patch(
        "omnigent.runner.subagent_routing",
        "write_advertisement",
        _write_advertisement,
        "6cbbc34ae135ef4b",
        "write the routing token file with an owner-only DACL; Windows has no os.fchmod",
    )
)
