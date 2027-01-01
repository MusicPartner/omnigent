"""Copilot SDK 2 registrations: launch settings, session start, permissions and child accounting.

The session itself lives in :mod:`omnigent.inner.copilot_sdk_session`.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Callable
from typing import Any

from omnigent._fork.patches import Patch, register, replaces_upstream
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

# How long the end of a turn waits for a sub-agent's model, effort and cost.
_CHILD_REPORT_S = 60.0


def _permission_mode_contribution(request: LaunchRequest) -> LaunchContribution | None:
    if request.harness == "copilot" and request.spec is not None:
        if permission_mode := request.spec.executor.config.get("permission_mode"):
            return LaunchContribution(
                env={"HARNESS_COPILOT_PERMISSION_MODE": str(permission_mode)}
            )
    return None


register_launch_contributor(
    LaunchContributor(
        "copilot-permission-mode",
        100,
        frozenset({LaunchStage.WORKER_SPAWN}),
        _permission_mode_contribution,
    )
)


def _cli_route_contribution(request: LaunchRequest) -> LaunchContribution | None:
    from omnigent._fork import copilot_routes

    if request.stage is LaunchStage.NATIVE_SESSION:
        return copilot_routes.native_launch_contribution(request)
    return copilot_routes.acp_spawn_contribution(request)


# Points a Copilot CLI, over ACP or in its native terminal, at the session's managed route.
register_launch_contributor(
    LaunchContributor(
        "copilot-cli-route",
        250,
        frozenset({LaunchStage.AGENT_PROCESS, LaunchStage.NATIVE_SESSION}),
        _cli_route_contribution,
    )
)


def _translate_child(original: Callable, module: Any) -> Callable:
    @functools.wraps(original)
    def translate(self, event, ctx):
        if isinstance(event, module.SubAgentCompleted):
            from omnigent._fork.copilot_children import Child, ChildCompletion
            from omnigent.inner.copilot_executor import _finalize_usage

            if isinstance(event, Child):
                ctx.emit(
                    ChildCompletion(
                        type="subagent.completed",
                        child_key=event.child_key,
                        ok=event.ok,
                        summary=event.summary,
                        model=event.model,
                        reasoning_effort=event.reasoning_effort,
                        usage=_finalize_usage(event.counters),
                    )
                )
                return None
        from omnigent._fork.copilot_session_report import SessionReport, SessionReportFrame

        if isinstance(event, SessionReport):
            ctx.emit(SessionReportFrame(**dataclasses.asdict(event)))
            return None
        return original(self, event, ctx)

    return translate


async def complete_child(client, *, completion, **kwargs) -> None:
    from omnigent.runner.acp_subagent_sessions import _complete_acp_subagent_child

    await _complete_acp_subagent_child(client, **kwargs)
    if not completion:
        return
    future = kwargs["child_id_future"]
    if not future.done() or future.cancelled() or future.exception() is not None:
        return
    from omnigent._fork.held_posts import post_latest

    reports = {}
    model = completion.get("model")
    if model:
        reports["external_model_change"] = {"model": model}
    if effort := completion.get("reasoning_effort"):
        reports["external_reasoning_effort_change"] = {"reasoning_effort": effort}
    if usage := completion.get("usage"):
        counters = {
            f"cumulative_{key}": value
            for key, value in usage.items()
            if key in {"input_tokens", "output_tokens", "cache_read_input_tokens", "cost_usd"}
        }
        if counters:
            reports["external_session_usage"] = {**counters, "model": model}
    for kind, data in reports.items():
        body = {"type": kind, "data": data}
        await post_latest(
            future.result(),
            kind,
            lambda body=body: client.post(f"/v1/sessions/{future.result()}/events", json=body),
            budget_s=_CHILD_REPORT_S,
        )


register(
    Patch(
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter._translate_event",
        _translate_child,
        "96a4c9a517b4b612",
        "carry SDK child accounting on the runner-only completion frame",
    )
)


@replaces_upstream
def _open_sdk2_session(original: Callable, _module: Any) -> Callable:
    @functools.wraps(original)
    async def ensure_session(
        self, state, model, tools, system_prompt, reasoning_effort=None
    ) -> None:
        if state.session is None:
            await self._sdk.open_session(state, model, tools, system_prompt, reasoning_effort)

    return ensure_session


@replaces_upstream
def _decide_sdk2_permission(original: Callable, module: Any) -> Callable:
    @functools.wraps(original)
    async def on_permission_request(self, request, invocation):
        from copilot.rpc import PermissionDecisionReject

        try:
            name, args = module._permission_policy_input(request, cwd=self._cwd)
        except module._PermissionPolicyInputError as exc:
            return PermissionDecisionReject(feedback=f"Denied by Omnigent policy: {exc}")
        return await self._sdk.decide_permission(request, invocation, name, args)

    return on_permission_request


def _interrupt(original: Callable, module: Any) -> Callable:
    @functools.wraps(original)
    async def interrupt_session(self, session_key: str) -> bool:
        state = self._session_states.get(session_key)
        if state is None:
            return False
        if state.user_stopped:
            return True
        if not self._sdk.stop_turn(state):
            return await original(self, session_key)
        state.user_stopped = True
        try:
            await module.asyncio.wait_for(state.session.abort(), timeout=0.5)
        except Exception as exc:  # noqa: BLE001 - any failed abort requires teardown
            module.logger.debug("CopilotExecutor: interrupt abort failed: %s", exc)
            await self.close_session(session_key)
        return True

    return interrupt_session


# The sign-in hint in ``copilot_login.py`` wraps this one, so it sees a failed start.
_EXECUTOR = "omnigent.inner.copilot_executor"
for _method, _factory, _digest, _reason in (
    ("_ensure_session", _open_sdk2_session, "df0bb67abcd3a8b5", "start the Copilot SDK 2 session"),
    (
        "_on_permission_request",
        _decide_sdk2_permission,
        "53ff739f6e0fbab1",
        "decide a native tool call by policy, permission mode and approval card",
    ),
    ("interrupt_session", _interrupt, "d285c6389ace0d8d", "keep a live SDK session after abort"),
    ("resumes_after_interrupt", lambda *_: lambda _self: True, None, "settle before reuse"),
):
    _attr = f"CopilotExecutor.{_method}"
    register(Patch(_EXECUTOR, _attr, _factory, _digest, _reason, create=_digest is None))


def _pictures_as_pictures(original: Callable, module: Any) -> Callable:
    @functools.wraps(original)
    def encode(result: object) -> object:
        pictured = module.decode_mcp_image_result(result)
        if pictured is None:
            return original(result)
        from copilot import ToolBinaryResult, ToolResult

        blocks = pictured.native_content()
        text = "\n".join(str(block["text"]) for block in blocks if block["type"] == "text")
        return ToolResult(
            text_result_for_llm=text,
            result_type="failure" if pictured.is_error else "success",
            error=(text or "The tool returned an error.") if pictured.is_error else None,
            binary_results_for_llm=[
                ToolBinaryResult(data=block["data"], mime_type=block["mimeType"], type="image")
                for block in blocks
                if block["type"] == "image"
            ],
        )

    return encode


register(
    Patch(
        "omnigent.inner.copilot_executor",
        "_encode_tool_result",
        _pictures_as_pictures,
        "4b77da2594ef63f3",
        "a picture from one of our tools reaches the model as a picture",
    )
)


def _ask_in_plan(original: Callable, module: Any) -> Callable:
    @functools.wraps(original)
    def make_handler(self, tool_name):
        run = original(self, tool_name)

        async def handler(invocation: Any) -> Any:
            arguments = module._coerce_args(getattr(invocation, "arguments", None))
            refusal = await self._sdk.refused_in_plan(tool_name, dict(arguments))
            if refusal is None:
                return await run(invocation)
            from copilot import ToolResult

            return ToolResult(
                text_result_for_llm=f"Tool {tool_name!r} did not run: {refusal}",
                result_type="failure",
                error=refusal,
            )

        return handler

    return make_handler


register(
    Patch(
        "omnigent.inner.copilot_executor",
        "CopilotExecutor._make_handler",
        _ask_in_plan,
        "313ff15897a43bc3",
        "in Plan, a person decides before one of our tools changes something",
    )
)


def _refuse_mode_commands(original: Callable, _module: Any) -> Callable:
    from omnigent._fork.copilot_modes import wrap_run_turn

    return wrap_run_turn(original)


def _keep_modes_on_resume(original: Callable, _module: Any) -> Callable:
    from omnigent._fork.copilot_modes import wrap_token_refresh

    return wrap_token_refresh(original)


register(
    Patch(
        "omnigent.inner.copilot_executor",
        "CopilotExecutor._refresh_gateway_token",
        _keep_modes_on_resume,
        "f38c97f964c8b885",
        "a session resumed with a new token gets its chosen modes again",
    )
)


register(
    Patch(
        "omnigent.inner.copilot_executor",
        "CopilotExecutor.run_turn",
        _refuse_mode_commands,
        "3ea8a04ce127d22d",
        "a turn cannot change the session's permission or execution mode",
    )
)
