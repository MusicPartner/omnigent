"""Run and book the chosen model on Codex without a terminal (all platforms).

A subscription login pins Codex's own provider ``openai``. Upstream then drops the chosen model,
as it does for a provider of the person's configuration, whose model names it cannot know, and
books the usage of such a turn without a model.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register

_EXECUTOR = "omnigent.inner.codex_executor"
_CODEX_PROVIDER = "openai"


def _run_turn(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    from omnigent.models.model_override import is_databricks_model_id

    @functools.wraps(original)
    def run_turn(
        self: Any, messages: Any, tools: Any, system_prompt: str, config: Any = None
    ) -> Any:
        # Only the turn reads this attribute: Codex got the provider itself when the executor
        # was made.
        pinned = vars(self).setdefault("_fork_pinned_provider", self._model_provider_override)
        if pinned == _CODEX_PROVIDER:
            model = (config.model if config else None) or self._model_override
            served = bool(model) and not is_databricks_model_id(model)
            self._model_provider_override = None if served else pinned
        return original(self, messages, tools, system_prompt, config)

    return run_turn


def _record_turn_usage(original: Callable[..., None], module: Any) -> Callable[..., None]:
    @functools.wraps(original)
    def record(self: Any, params: Any, model: str | None) -> None:
        original(self, params, model or self._thread_model)

    return record


register(
    Patch(
        _EXECUTOR,
        "CodexExecutor.run_turn",
        _run_turn,
        "d30c4f53bfa67672",
        "a subscription runs the model that the person chose",
        layer=1,
    )
)
register(
    Patch(
        _EXECUTOR,
        "_CodexAppServerSession._record_turn_usage",
        _record_turn_usage,
        "fd7d49efcf4e3034",
        "book the model that Codex reported when none was chosen",
    )
)
