"""Let SDK and ACP agents ask for a secret without it entering the session (all platforms).

Behind the ``request_secret`` release flag. The harness logic lives in
:mod:`omnigent.inner.request_secret_tool`, the server side in
:mod:`omnigent.server.fork_request_secret`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.central_settings import registry
from omnigent._fork.patches import Patch, register
from omnigent.server.feature_flags import Feature

_ADAPTER = "omnigent.runtime.harnesses._executor_adapter"


def _normalize_tool_schemas(original: Any, module: Any) -> Any:
    from omnigent.inner import request_secret_tool

    return request_secret_tool.wrap_normalize_tool_schemas(original)


def _stable_tool_executor(original: Any, module: Any) -> Any:
    from omnigent.inner import request_secret_tool

    return request_secret_tool.wrap_stable_tool_executor(original)


def _on_shutdown(original: Any, module: Any) -> Any:
    from omnigent.inner import request_secret_tool

    return request_secret_tool.wrap_on_shutdown(original)


def _resolve_elicitation(original: Any, module: Any) -> Any:
    from omnigent.server import fork_request_secret

    return fork_request_secret.wrap_resolve_elicitation(original)


register(
    Patch(
        _ADAPTER,
        "_normalize_tool_schemas",
        _normalize_tool_schemas,
        "b61dad4acb3dd1cb",
        "list the request_secret tool with a turn's Omnigent tools",
    )
)
register(
    Patch(
        _ADAPTER,
        "ExecutorAdapter._stable_tool_executor",
        _stable_tool_executor,
        "9cda087c1cab8ff5",
        "answer request_secret in the harness instead of dispatching it",
    )
)
register(
    Patch(
        _ADAPTER,
        "ExecutorAdapter.on_shutdown",
        _on_shutdown,
        "c1c051116cf98756",
        "remove a session's request_secret files when its adapter shuts down",
    )
)
register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_resolve_elicitation",
        _resolve_elicitation,
        "4586d170e68fb86d",
        "drop a request_secret answer from the stored verdicts",
    )
)
registry.register(
    registry.CentralSetting(
        name="request_secret",
        title="Secret request tool",
        description=(
            "Offer the request_secret tool to agents on every runner. The typed "
            "value is kept in a file until the agent process stops; any other process of the "
            "same user can read that file."
        ),
        feature=Feature.REQUEST_SECRET,
        default_value=False,
        allowed_values=(True, False),
        applies=registry.APPLIES_NEW_SESSIONS,
        env_var="OMNIGENT_SERVER_REQUEST_SECRET",
        resolve=registry.resolve_enforced_or_local,
        order=50,
    )
)
