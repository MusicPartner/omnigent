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


def _model_auth_provenance(original: Any, module: Any) -> Any:
    from omnigent.inner.windows_model_auth import wrap_validate_provenance_chain

    return wrap_validate_provenance_chain(original)


def _private_tokens_file(original: Any, module: Any) -> Any:
    from omnigent import windows_auth_tokens

    return windows_auth_tokens.wrap_write_tokens_file(original)


def _copilot_policy_input(original: Any, module: Any) -> Any:
    from omnigent.inner.windows_copilot_policy import wrap_permission_policy_input

    return wrap_permission_policy_input(original)


def _copilot_write_path(original: Any, module: Any) -> Any:
    from omnigent.inner.windows_copilot_policy import wrap_normalize_write_path

    return wrap_normalize_write_path(original, module._PermissionPolicyInputError)


def _acp_tool_call(original: Any, module: Any) -> Any:
    from omnigent.inner.windows_acp_policy import wrap_extract_tool_call

    return wrap_extract_tool_call(original)


def _acp_windows_path_split(original: Any, module: Any) -> Any:
    from omnigent.native.windows_mux_shim import _ModuleProxy

    def split(command: str, *args: Any, **kwargs: Any) -> list[str]:
        from omnigent import _platform
        from omnigent.native.shell import split_command

        # POSIX-mode splitting would eat the backslashes of a Windows path.
        if _platform.IS_WINDOWS and not args and not kwargs:
            return split_command(command, windows=True)
        return list(original.split(command, *args, **kwargs))

    return _ModuleProxy(original, {"split": split})


def _catalog_is_stale(original: Any, module: Any) -> Any:
    from omnigent.models import windows_catalog_store

    return windows_catalog_store.wrap_catalog_is_stale(module, original)


def _catalog_write_once(original: Any, module: Any) -> Any:
    from omnigent.models import windows_catalog_store

    return windows_catalog_store.wrap_write_catalog(module, original)


def _copilot_cli_login_readiness(original: Any, module: Any) -> Any:
    from omnigent.onboarding import copilot_cli_login

    return copilot_cli_login.wrap_harness_availability(original)


def _copilot_login_hint(original: Any, module: Any) -> Any:
    from omnigent.onboarding import copilot_cli_login

    return copilot_cli_login.wrap_ensure_session(original)


def _copilot_login_before_gh(original: Any, module: Any) -> Any:
    from omnigent.onboarding import copilot_cli_login

    return copilot_cli_login.wrap_ambient_github_token(original)


def _copilot_model_options(original: Any, module: Any) -> Any:
    from omnigent.inner import copilot_models

    return copilot_models.wrap_handle_model_options(original)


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
register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "_harness_availability",
        _copilot_cli_login_readiness,
        "e839936ce133c95c",
        "count a `copilot login` session as a Copilot credential when no token resolves",
    )
)
register(
    Patch(
        "omnigent.inner.copilot_executor",
        "CopilotExecutor._ensure_session",
        _copilot_login_hint,
        "342a72c320b4aa9a",
        "tell a token-less user to run `copilot login` when the session cannot start",
    )
)
register(
    Patch(
        "omnigent.inner.copilot_executor",
        "_ambient_github_token",
        _copilot_login_before_gh,
        "d0e85b88c349d726",
        "use a `copilot login` session before the `gh` CLI token, in the Copilot CLI's order",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._handle_model_options",
        _copilot_model_options,
        "b35c480cb74c3a90",
        "list the Copilot account's models in the launch picker instead of failing as unsupported",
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


def _runner_env_path_refresh(original: Any, module: Any) -> Any:
    from omnigent._fork import server_runner_settings
    from omnigent.host.windows_path_refresh import wrap_build_runner_env

    return wrap_build_runner_env(server_runner_settings.wrap_build_runner_env(original))


register(
    Patch(
        "omnigent.host.connect",
        "_build_runner_env",
        _runner_env_path_refresh,
        "f72b00d6ee672150",
        "give new runners the server's settings from their launch frame and, on Windows, "
        "the current User and Machine PATH (tools installed after host start)",
    )
)
register(
    Patch(
        "omnigent.inner.copilot_executor",
        "_permission_policy_input",
        _copilot_policy_input,
        "b8d1a64943ed20c5",
        "name a Copilot shell request PowerShell on Windows",
    )
)
register(
    Patch(
        "omnigent.inner.copilot_executor",
        "_normalize_copilot_write_path",
        _copilot_write_path,
        "c7aa5df15076cd40",
        "read backslashes in a Copilot write path as Windows separators",
    )
)
register(
    Patch(
        "omnigent.inner.acp_executor",
        "shlex",
        _acp_windows_path_split,
        None,
        "split an ACP agent command without eating a Windows path's backslashes",
    )
)
register(
    Patch(
        "omnigent.inner.acp_executor",
        "AcpExecutor._extract_tool_call",
        _acp_tool_call,
        "5a345ffeaa3987b7",
        "name an ACP agent's command execution PowerShell so shell policies judge it",
    )
)
