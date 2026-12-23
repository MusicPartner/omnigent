"""Windows wrappers for the native Codex app-server and the Codex executor."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_APP_SERVER = "omnigent.harnesses.codex_native.app_server"
_EXECUTOR = "omnigent.inner.codex_executor"
_NATIVE = "omnigent.harnesses.codex_native"


def _run_codex_native(original: Any, module: Any) -> Any:
    from omnigent.harnesses.codex_native import windows_native_patches

    return windows_native_patches.wrap_run_codex_native(module, original)


def _mcp_overrides(original: Any, module: Any) -> Any:
    from omnigent.harnesses.codex_native import windows_native_patches

    return windows_native_patches.wrap_codex_mcp_config_overrides(original)


def _reap(original: Any, module: Any) -> Any:
    from omnigent.harnesses.codex_native import windows_native_patches

    return windows_native_patches.wrap_reap_for_state_dir(module, original)


def _is_windows(original: Any, module: Any) -> bool:
    from omnigent._platform import IS_WINDOWS

    return IS_WINDOWS


def _app_server_leaf() -> Any:
    from omnigent.harnesses.codex_native import windows_app_server

    return windows_app_server


def _diagnostic_env(original: Any, module: Any) -> Any:
    return _app_server_leaf()._wrap_diagnostic_env(original)


def _policy_hook_command(original: Any, module: Any) -> Any:
    return _app_server_leaf()._wrap_policy_hook_command(module, original)


def _evaluation_request(original: Any, module: Any) -> Any:
    from omnigent.harnesses.codex_native import windows_hook_dialect

    return windows_hook_dialect.wrap_evaluation_request(original)


def _app_server_hidden_console(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_os_text

    return windows_os_text.wrap_no_window_async(original)


def _route_turn_hook(original: Any, module: Any) -> Any:
    return _app_server_leaf()._wrap_route_turn_hook(original)


def _terminal_env(original: Any, module: Any) -> Any:
    return _app_server_leaf()._wrap_terminal_env(module, original)


def _find_codex_cli(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_windows

    return codex_windows.wrap_find_codex_cli(module, original)


def _clean_codex_env(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_windows

    return codex_windows.wrap_clean_codex_env(original)


def _router_hook_command(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_windows

    return codex_windows.wrap_router_hook_command(original)


def _populate_codex_home(original: Any, module: Any) -> Any:
    import functools

    from omnigent.inner import codex_windows, windows_links

    link_dirs = functools.partial(windows_links.link_codex_home_dirs, module)
    return windows_links.before(link_dirs)(codex_windows.wrap_populate_codex_home_config(original))


def _inventory_plugins(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_windows

    return codex_windows.wrap_inventory_plugins(module, original)


register(
    Patch(
        "omnigent.spec.codex_plugin_skills",
        "_inventory_plugins",
        _inventory_plugins,
        "cb49d5bb46e118a0",
        "do not rerun a plugin list that just timed out on Windows, and log each cause once",
    )
)
for _module in (_APP_SERVER, _EXECUTOR):
    register(
        Patch(
            _module,
            "IS_WINDOWS",
            _is_windows,
            None,
            "expose the host platform flag the Windows wrappers read",
            create=True,
        )
    )
for _attr, _factory, _fp, _why in (
    (
        "codex_app_server_diagnostic_env",
        _diagnostic_env,
        "e20ae6a416bf482f",
        "prefer a native PowerShell on PATH",
    ),
    (
        "_codex_policy_hook_command",
        _policy_hook_command,
        "5690177fa60a3dee",
        "render the policy hook for Windows",
    ),
    (
        "_codex_route_turn_hook",
        _route_turn_hook,
        "e7ce68b149d3cad4",
        "re-quote the route-turn hook for Windows",
    ),
    (
        "codex_terminal_env",
        _terminal_env,
        "dbd949151eb3bc0a",
        "prepare the terminal env for native PowerShell",
    ),
):
    register(Patch(_APP_SERVER, _attr, _factory, _fp, _why))
register(
    Patch(
        _APP_SERVER,
        "CodexNativeAppServer._spawn_app_server_process",
        _app_server_hidden_console,
        "fbb5f4a9bbb96b1c",
        "give the app-server a hidden console so the cmd.exe running each hook opens no window",
    )
)
for _attr, _factory, _fp, _why in (
    (
        "_find_codex_cli",
        _find_codex_cli,
        "9900c2c98817d4c3",
        "prefer the native codex.exe over npm shims",
    ),
    (
        "_clean_codex_env",
        _clean_codex_env,
        "968b707ac6c9ed24",
        "prefer a native PowerShell on PATH",
    ),
    (
        "_codex_router_hook_command",
        _router_hook_command,
        "70db230cc2b87632",
        "re-quote the router hook for Windows",
    ),
    (
        "_populate_codex_home_config",
        _populate_codex_home,
        "e7a53200113d16a1",
        "sync credentials and junction shared dirs where Windows cannot create a symlink",
    ),
):
    register(Patch(_EXECUTOR, _attr, _factory, _fp, _why))
register(
    Patch(
        "omnigent.harnesses.codex_native.hook",
        "hook_payload_to_evaluation_request",
        _evaluation_request,
        "6d81bc0744824058",
        "report Codex shell calls on Windows as PowerShell",
    )
)
register(
    Patch(
        f"{_NATIVE}.main",
        "run_codex_native",
        _run_codex_native,
        "b6c08dc69c421df2",
        "fall back to the default codex command when none is given",
    )
)
register(
    Patch(
        f"{_NATIVE}.bridge",
        "codex_mcp_config_overrides",
        _mcp_overrides,
        "b27fdb1acbb32724",
        "JSON-quote the MCP interpreter path so Windows backslashes survive",
    )
)
register(
    Patch(
        f"{_NATIVE}.process_registry",
        "reap_codex_native_processes_for_state_dir",
        _reap,
        "e1cfe0a8d91e51ae",
        "match and stop Windows app-servers by their private CODEX_HOME",
    )
)
