"""Windows wrappers for the native Codex app-server and the Codex executor."""

# ruff: noqa: ARG001

from __future__ import annotations

import os
import re
import string
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, passthrough, register, replaces_upstream

_APP_SERVER = "omnigent.harnesses.codex_native.app_server"
_EXECUTOR = "omnigent.inner.codex_executor"
_NATIVE = "omnigent.harnesses.codex_native"


def _mcp_overrides(original: Any, module: Any) -> Any:
    from omnigent.harnesses.codex_native import windows_native_patches

    return windows_native_patches.wrap_codex_mcp_config_overrides(original)


def _reap(original: Any, module: Any) -> Any:
    from omnigent.harnesses.codex_native import windows_native_patches

    return windows_native_patches.wrap_reap_for_state_dir(module, original)


def _trust_keys(folder: Path) -> tuple[str, str]:
    """The two spellings of *folder* that Codex looks up, in its order."""
    # Codex drops the device prefix of a drive path, but keeps one on a resolved share.
    given = re.sub(r"^\\\\[?.]\\(?=[A-Za-z]:\\)", "", str(folder))
    resolved = str(Path(given).resolve())
    if resolved.startswith("\\\\") and not resolved.startswith("\\\\?\\"):
        resolved = "\\\\?\\UNC" + resolved[1:]
    return resolved, given


@replaces_upstream
def _layer_trusted(original: Any, module: Any) -> Any:
    """Find a project's saved trust under the spellings that Codex accepts on Windows.

    Codex folds the ASCII letters of a saved path and nothing else: ``/``, a device prefix or a
    short name make another path. Of several spellings the all lower-case one counts, else the
    first in sort order.
    """
    if os.name != "nt":
        return passthrough(original)
    fold = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)

    def trusted(projects: Any, *candidates: Path | None) -> bool:
        saved: dict[str, bool] = {}
        for path in sorted(projects) if isinstance(projects, dict) else ():
            project, folded = projects[path], path.translate(fold)
            level = project.get("trust_level") if isinstance(project, dict) else None
            if level in ("trusted", "untrusted") and (path == folded or folded not in saved):
                saved[folded] = level == "trusted"
        keys = (
            key.translate(fold) for folder in candidates if folder for key in _trust_keys(folder)
        )
        return next((saved[key] for key in keys if key in saved), False)

    return trusted


def _app_server_leaf() -> Any:
    from omnigent.harnesses.codex_native import windows_app_server

    return windows_app_server


def _diagnostic_env(original: Any, module: Any) -> Any:
    return _app_server_leaf()._wrap_diagnostic_env(original)


def _policy_allow_cache(original: Any, module: Any) -> Any:
    return _app_server_leaf()._wrap_policy_allow_cache(module, original)


def _evaluation_request(original: Any, module: Any) -> Any:
    from omnigent.harnesses.codex_native import windows_hook_dialect

    return windows_hook_dialect.wrap_evaluation_request(original)


def _app_server_hidden_console(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_os_text

    return windows_os_text.wrap_no_window_async(original)


def _route_turn_hook(original: Any, module: Any) -> Any:
    return _app_server_leaf()._wrap_route_turn_hook(original)


def _terminal_env(original: Any, module: Any) -> Any:
    return _app_server_leaf()._wrap_terminal_env(original)


def _find_codex_cli(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_windows

    return codex_windows.wrap_find_codex_cli(original)


def _build_server(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_windows

    return codex_windows.wrap_build_server(original)


def _cli_missing_message(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_windows

    return codex_windows.wrap_cli_missing_message(original)


def _harness_cli_binary(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_windows

    return codex_windows.wrap_harness_cli_binary(original)


def _configured_codex(original: Any, module: Any) -> Any:
    """Run the ``codex.exe`` behind a configured npm shim, and never the shim itself.

    A path without a program is passed over, as in the terminal and in the host's list.
    """

    def resolve(canonical: str) -> str | None:
        from omnigent._platform import resolve_cli_binary
        from omnigent.inner import codex_windows

        configured: str | None = original(canonical)
        if configured is None or resolve_cli_binary(configured) is None:
            return None
        if os.name != "nt":
            return configured
        native = codex_windows.prefer_native_codex_exe(configured, on_path=False)
        if native is None:
            raise ImportError(codex_windows.lone_batch_file(configured))
        return native

    return resolve


def _clean_codex_env(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_windows

    return codex_windows.wrap_clean_codex_env(original)


def _router_hook_command(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_windows

    return codex_windows.wrap_router_hook_command(original)


def _cleanup_process_cwd(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_windows

    return codex_windows.wrap_cleanup_process_cwd(original)


def _prepare_codex_worker(original: Any, module: Any) -> Any:
    from omnigent.inner import codex_windows

    return codex_windows.wrap_prepare_codex_worker(original)


def _populate_codex_home(original: Any, module: Any) -> Any:
    import functools

    from omnigent.inner import codex_windows, windows_links

    link_dirs = functools.partial(windows_links.link_codex_home_dirs, module)
    return windows_links.before(link_dirs)(codex_windows.wrap_populate_codex_home_config(original))


for _attr, _factory, _fp, _why in (
    (
        "codex_app_server_diagnostic_env",
        _diagnostic_env,
        "e20ae6a416bf482f",
        "prefer a native PowerShell on PATH",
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
    (
        "build_codex_native_server",
        _build_server,
        "ad1a30996d930a2c",
        "say why a Codex that is only a batch file does not start",
    ),
):
    register(Patch(_APP_SERVER, _attr, _factory, _fp, _why))
register(
    Patch(
        _APP_SERVER,
        "policy_allow_cache",
        _policy_allow_cache,
        None,
        "quote upstream's policy hook argv for Windows where POSIX wraps it in an sh guard",
    )
)
register(
    Patch(
        _APP_SERVER,
        "CodexNativeAppServer._spawn_app_server_process",
        _app_server_hidden_console,
        "b236ef03aff3f51b",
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
        "CodexExecutor._cli_missing_message",
        _cli_missing_message,
        "699d3ad919405d33",
        "say why a Codex that is only a batch file does not start",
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
    (
        "_CodexAppServerSession._cleanup_process_cwd",
        _cleanup_process_cwd,
        "29413d6677be448b",
        "remove read-only files too, so a closed session leaves no private home behind",
    ),
):
    register(Patch(_EXECUTOR, _attr, _factory, _fp, _why))
register(
    Patch(
        _EXECUTOR,
        "prepare_codex_worker",
        _prepare_codex_worker,
        "2750d750165543c3",
        "give each session its own temp folder, not all of TEMP for Codex's sandbox to open",
        # Above codex_sdk_policy, which wraps the same name on every platform.
        layer=1,
    )
)
register(
    Patch(
        "omnigent.onboarding.harness_install",
        "harness_cli_binary",
        _harness_cli_binary,
        "f9b7bfa4124de7d2",
        "do not report a Codex or Claude as installed that is only a batch file",
        # Above harness_state, which looks up the program that a variable names.
        layer=2,
    )
)
register(
    Patch(
        "omnigent.inner.codex_harness",
        "resolve_harness_path",
        _configured_codex,
        "b78bf27817e77839",
        "run the codex.exe behind a configured npm shim, and pass over a path without a program",
    )
)
register(
    Patch(
        "omnigent.harnesses.codex_native.hook",
        "hook_payload_to_evaluation_request",
        _evaluation_request,
        "7be3b408b01a1707",
        "report Codex shell calls on Windows as PowerShell",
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
register(
    Patch(
        "omnigent.mcp_disabled_servers",
        "_codex_layer_trusted",
        _layer_trusted,
        "8dbfeaf25feb82d2",
        "see a project's Codex settings exactly when Codex itself loads them",
    )
)
