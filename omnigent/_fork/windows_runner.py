"""Runner, orchestration, terminal transport and Claude launch wrappers."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_TERMINALS = "omnigent.terminals"
_WS_COMMON = "omnigent.terminals.ws_common"
_PROGRAM_STATUS = "omnigent.terminals.program_status"
_ORCHESTRATION = "omnigent.runner.native.orchestration"
_INTERRUPT = "omnigent.runner.native.interrupt"
_ROUTING = "omnigent.runner.routing"
_CLAUDE_MAIN = "omnigent.harnesses.claude_native.main"
_BACKEND_NAMES = (
    "PsmuxTerminalMuxBackend",
    "TerminalMuxBackend",
    "TmuxTerminalMuxBackend",
    "default_terminal_mux_backend",
)


def _is_windows(original: Any, module: Any) -> bool:
    from omnigent._platform import IS_WINDOWS

    return IS_WINDOWS


def _backend_name(name: str) -> Any:
    def factory(original: Any, module: Any) -> Any:
        from omnigent.terminals import backend

        return getattr(backend, name)

    return factory


def _terminal_all(original: Any, module: Any) -> Any:
    return sorted({*original, *_BACKEND_NAMES})


def _ws_common_asyncio(original: Any, module: Any) -> Any:
    from omnigent._fork.mux_proxies import _host_mux_is_windows
    from omnigent.native import windows_mux_shim

    # The same flag as mux_program(), so the argv head and this rewrite always agree.
    return windows_mux_shim.proxy_asyncio(original, _host_mux_is_windows)


def _claude_shutil(original: Any, module: Any) -> Any:
    from omnigent.harnesses.claude_native import windows_launch
    from omnigent.native import windows_mux_shim

    return windows_mux_shim.proxy_shutil(original, lambda: bool(windows_launch.IS_WINDOWS))


def _stop(original: Any, module: Any) -> Any:
    from omnigent.runner.native import windows_interrupt

    return windows_interrupt.wrap_stop(original, module)


def _client_for_runner(original: Any, module: Any) -> Any:
    from omnigent.runner import transport_locator

    return transport_locator.wrap_client_for_runner(original)


def _router_aclose(original: Any, module: Any) -> Any:
    from omnigent.runner import transport_locator

    return transport_locator.wrap_aclose(original)


def _terminal_env(original: Any, module: Any) -> Any:
    from omnigent._fork import outbound_privacy
    from omnigent.harnesses.claude_native import windows_launch

    return windows_launch.wrap_terminal_env(outbound_privacy.wrap_claude_terminal_env(original))


def _handle_loop_exception(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_entry

    return windows_entry.wrap_handle_loop_exception(original, module)


def _entry_wrapper(name: str) -> Any:
    def factory(original: Any, module: Any) -> Any:
        from omnigent.runner import windows_entry

        return getattr(windows_entry, name)(original, is_windows=lambda: bool(module.IS_WINDOWS))

    return factory


def _run_claude_native(original: Any, module: Any) -> Any:
    from omnigent.harnesses.claude_native import windows_launch

    return windows_launch.wrap_run_claude_native(original, module)


def _claude_terminal_request(original: Any, module: Any) -> Any:
    from omnigent.harnesses.claude_native import windows_env_unset

    return windows_env_unset.wrap_terminal_request(original)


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


def _write_routing_advertisement(original: Any, module: Any) -> Any:
    from omnigent.runner import windows_routing_advertisement

    return windows_routing_advertisement.wrap_write_advertisement(
        original, module.ADVERTISEMENT_FILE
    )


def _delete_bridge_dirs(original: Any, module: Any) -> Any:
    from omnigent.native import windows_bridge_cleanup

    return windows_bridge_cleanup.wrap_delete_native_bridge_dirs(original, module)


for _name in _BACKEND_NAMES:
    register(
        Patch(
            _TERMINALS,
            _name,
            _backend_name(_name),
            None,
            "re-export the terminal multiplexer backends",
            create=True,
        )
    )
register(Patch(_TERMINALS, "__all__", _terminal_all, None, "list the re-exported backends"))
register(
    Patch(
        "omnigent.runner.subagent_routing",
        "write_advertisement",
        _write_routing_advertisement,
        "6cbbc34ae135ef4b",
        "write the routing token advertisement with an owner-only DACL; Windows has no fchmod",
    )
)
register(
    Patch(
        _WS_COMMON,
        "IS_WINDOWS",
        _is_windows,
        None,
        "expose the host platform flag the Windows wrappers read",
        create=True,
    )
)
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
        _PROGRAM_STATUS,
        "IS_WINDOWS",
        _is_windows,
        None,
        "expose the host platform flag the Windows wrappers read",
        create=True,
    )
)
register(
    Patch(
        _CLAUDE_MAIN,
        "shutil",
        _claude_shutil,
        None,
        "look up the host multiplexer where the source says tmux",
    )
)
register(
    Patch(
        _CLAUDE_MAIN,
        "build_native_claude_terminal_env",
        _terminal_env,
        "e83ab2d5fbf336c5",
        "add the PowerShell settings the native pane needs",
    )
)
register(
    Patch(
        _CLAUDE_MAIN,
        "run_claude_native",
        _run_claude_native,
        "fa56998bf35a3326",
        "fall back to the default Claude command when it is blank",
    )
)
register(
    Patch(
        _CLAUDE_MAIN,
        "_claude_terminal_request",
        _claude_terminal_request,
        "f011f92d5e68ecc8",
        "unset inherited auth variables through the terminal spec; Windows has no env command",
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
        _ROUTING,
        "RunnerRouter._client_for_runner",
        _client_for_runner,
        "0175e8b1db3244e1",
        "route through a configured local runner transport locator",
    )
)
register(
    Patch(
        _ROUTING,
        "RunnerRouter.aclose",
        _router_aclose,
        "47436512ecfffb0f",
        "close clients owned by the transport locator",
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
