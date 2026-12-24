"""Compose harness launches from registered contributors and route sources.

Each feature registers its own contributor (``omnigent.runtime.launch_contributions``) and
route source (``omnigent.model_routes``); this topic owns the one wrapper at each place
upstream builds a launch, so no feature composes another's wrapper: the runner's session
init and close and its spawn environment, an ACP agent's environment, the Claude native
terminal's, and the Codex SDK and native app-server overrides.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_RUNNER_APP = "omnigent.runner.app"
_CODEX_APP_SERVER = "omnigent.harnesses.codex_native.app_server"


def _stage_wrapper(name: str) -> Any:
    def factory(original: Any, module: Any) -> Any:
        from omnigent.runtime import launch_contributions

        return getattr(launch_contributions, name)(original)

    return factory


for _module, _attr, _wrapper, _fingerprint, _reason in (
    (
        _RUNNER_APP,
        "_build_spawn_env_from_spec",
        "wrap_build_spawn_env",
        "ff460da9063fc45b",
        "add each feature's contribution to a harness worker's spawn environment, in order",
    ),
    (
        _RUNNER_APP,
        "parse_runner_session_init_envelope",
        "wrap_parse_envelope",
        "20bb5955d4db3c23",
        "remember each session's init labels for its launches",
    ),
    (
        _RUNNER_APP,
        "_ensure_session_subagent_router",
        "wrap_ensure_router",
        "6f4afe8cb1bc938f",
        "prepare a session's model route at init",
    ),
    (
        _RUNNER_APP,
        "forget_session_routing_class",
        "wrap_forget",
        "110bcdc55bdddf1f",
        "drop a closed session's launch state",
    ),
    (
        "omnigent.inner.acp_executor",
        "AcpExecutor._build_spawn_env",
        "wrap_acp_spawn_env",
        "c40f216c0607163d",
        "add each feature's contribution to an ACP agent's spawn environment, in order",
    ),
    (
        "omnigent.harnesses.claude_native.main",
        "build_native_claude_terminal_env",
        "wrap_claude_terminal_env",
        "678f0327d2657aca",
        "add each feature's contribution to the native Claude terminal environment, in order",
    ),
    (
        _CODEX_APP_SERVER,
        "prepare_codex_provider_config",
        "wrap_codex_provider_config",
        "6f94fe6979d38832",
        "add each feature's Codex overrides to the provider config the TUI and SDK use",
    ),
    (
        _CODEX_APP_SERVER,
        "_build_native_codex_app_server_argv",
        "wrap_codex_app_server_argv",
        "68c884347d10d9e4",
        "add each feature's Codex overrides to every native app-server launch",
    ),
    (
        "omnigent.inner.codex_executor",
        "_CodexAppServerSession._spawn_and_initialize",
        "wrap_codex_sdk_spawn",
        "d6c9657484339691",
        "add each feature's Codex overrides to every Codex SDK worker spawn",
    ),
):
    register(Patch(_module, _attr, _stage_wrapper(_wrapper), _fingerprint, _reason))
