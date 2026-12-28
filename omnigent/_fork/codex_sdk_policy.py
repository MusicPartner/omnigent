"""Gate the Codex SDK harness's own tools through Omnigent policies (all platforms).

Not Windows-specific and an upstream candidate: the wrappers apply on every host.
The logic lives in :mod:`omnigent.inner.codex_sdk_policy_hook`.
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_EXECUTOR = "omnigent.inner.codex_executor"


def _leaf() -> Any:
    from omnigent.inner import codex_sdk_policy_hook

    return codex_sdk_policy_hook


def _ensure_app_session(original: Any, module: Any) -> Any:
    return _leaf().wrap_ensure_app_session(original)


def _run_turn(original: Any, module: Any) -> Any:
    return _leaf().wrap_run_turn(original)


def _start_unchecked(original: Any, module: Any) -> Any:
    return _leaf().wrap_start_unchecked(module, original)


def _request(original: Any, module: Any) -> Any:
    return _leaf().wrap_request(original)


def _prepare_codex_worker(original: Any, module: Any) -> Any:
    return _leaf().wrap_prepare_codex_worker(original)


for _attr, _factory, _fp, _why in (
    (
        "CodexExecutor._ensure_app_session",
        _ensure_app_session,
        "25efc8dfda300003",
        "hand each Codex session the executor's policy evaluator",
    ),
    (
        "CodexExecutor.run_turn",
        _run_turn,
        "d30c4f53bfa67672",
        "ask once about a call of the agent's MCP servers",
    ),
    (
        "_CodexAppServerSession._start_unchecked",
        _start_unchecked,
        "19e85a988457f47f",
        "run the PreToolUse policy gate and trust its hook",
    ),
    (
        "_CodexAppServerSession._request",
        _request,
        "9f332ffe72078584",
        "a refused thread does not repeat the configuration in the chat",
    ),
    (
        "prepare_codex_worker",
        _prepare_codex_worker,
        "2750d750165543c3",
        "register the policy hook once the worker's network reach is known",
    ),
):
    register(Patch(_EXECUTOR, _attr, _factory, _fp, _why))
