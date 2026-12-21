"""Compose the runner's harness launch from registered contributors and route sources.

Each feature registers its own contributor (``omnigent.runtime.launch_contributions``) and
route source (``omnigent.model_routes``); this topic owns the wrappers at the runner's
spawn-environment key and at its session init and close, so no feature composes another's
wrapper.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_RUNNER_APP = "omnigent.runner.app"


def _spawn_env(original: Any, module: Any) -> Any:
    from omnigent.runtime import launch_contributions

    return launch_contributions.wrap_build_spawn_env(original)


def _parse_envelope(original: Any, module: Any) -> Any:
    from omnigent.runtime import launch_contributions

    return launch_contributions.wrap_parse_envelope(original)


def _ensure_router(original: Any, module: Any) -> Any:
    from omnigent.runtime import launch_contributions

    return launch_contributions.wrap_ensure_router(original)


def _forget(original: Any, module: Any) -> Any:
    from omnigent.runtime import launch_contributions

    return launch_contributions.wrap_forget(original)


register(
    Patch(
        _RUNNER_APP,
        "_build_spawn_env_from_spec",
        _spawn_env,
        "ff460da9063fc45b",
        "add each feature's contribution to a harness worker's spawn environment, in order",
    )
)
register(
    Patch(
        _RUNNER_APP,
        "parse_runner_session_init_envelope",
        _parse_envelope,
        "20bb5955d4db3c23",
        "remember each session's init labels for its launches",
    )
)
register(
    Patch(
        _RUNNER_APP,
        "_ensure_session_subagent_router",
        _ensure_router,
        "6f4afe8cb1bc938f",
        "prepare a session's model route at init",
    )
)
register(
    Patch(
        _RUNNER_APP,
        "forget_session_routing_class",
        _forget,
        "110bcdc55bdddf1f",
        "drop a closed session's launch state",
    )
)
