"""Route Copilot sessions through a project's managed connection (all platforms).

The logic lives in :mod:`omnigent.runner.copilot_connection` (runner side) and
:mod:`omnigent.inner.copilot_provider` (Copilot SDK harness side). The Copilot CLI
agent's environment is wired in :mod:`omnigent._fork.acp_copilot_policy`, which
already wraps ``AcpExecutor._build_spawn_env``.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_RUNNER_APP = "omnigent.runner.app"


def _parse_envelope(original: Any, module: Any) -> Any:
    from omnigent.runner import copilot_connection

    return copilot_connection.wrap_parse_envelope(original)


def _ensure_router(original: Any, module: Any) -> Any:
    from omnigent.runner import copilot_connection

    return copilot_connection.wrap_ensure_router(original)


def _spawn_env(original: Any, module: Any) -> Any:
    from omnigent.runner import copilot_connection

    return copilot_connection.wrap_build_spawn_env(original)


def _forget(original: Any, module: Any) -> Any:
    from omnigent.runner import copilot_connection

    return copilot_connection.wrap_forget(original)


def _build_executor(original: Any, module: Any) -> Any:
    from omnigent.inner import copilot_provider

    return copilot_provider.wrap_build_copilot_executor(original)


register(
    Patch(
        _RUNNER_APP,
        "parse_runner_session_init_envelope",
        _parse_envelope,
        "20bb5955d4db3c23",
        "remember whether a session init routes Copilot through a managed connection",
    )
)
register(
    Patch(
        _RUNNER_APP,
        "_ensure_session_subagent_router",
        _ensure_router,
        "6f4afe8cb1bc938f",
        "fetch a routed Copilot session's managed connection key at session init",
    )
)
register(
    Patch(
        _RUNNER_APP,
        "_build_spawn_env_from_spec",
        _spawn_env,
        "15429bb487e4a85a",
        "hand a routed Copilot session's harness its managed connection as a BYOK provider",
    )
)
register(
    Patch(
        _RUNNER_APP,
        "forget_session_routing_class",
        _forget,
        "110bcdc55bdddf1f",
        "drop a closed session's Copilot connection",
    )
)
register(
    Patch(
        "omnigent.inner.copilot_harness",
        "_build_copilot_executor",
        _build_executor,
        "009c1fa96a57b194",
        "run a Copilot SDK session on its project's managed connection (BYOK provider)",
    )
)
