"""Omnigent policies for every tool call of native Copilot, and no terminal without them."""

from __future__ import annotations

import functools
import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from fastapi import Response

_ALLOW = {"permissionDecision": "allow"}
# Set on the server's ALLOW when a person approved the call.
_APPROVED = "approved"


class _NoVerdictError(Exception):
    """No policy verdict could be had; the message tells a person why."""


def hook_answer(bridge_dir: Path, payload: dict[str, Any]) -> dict[str, object] | None:
    """Return Copilot's answer to one tool event, or ``None`` to leave the call to Copilot.

    Anything that is not clearly a tool's result counts as a call, and a call without a
    verdict is denied. The keys that tell them apart come from Copilot, not from the model.
    """
    from omnigent._fork.copilot_native_questions import ASK_USER_TOOL, ask_person
    from omnigent.native.native_policy_hook import fail_closed_hook_output

    started_at = time.time()
    if "toolResult" in payload:
        event = "PostToolUse"
    else:
        event = "PostToolUseFailure" if "error" in payload else "PreToolUse"
    try:
        verdict = _verdict(bridge_dir, event, payload)
        if (event, payload["toolName"]) == ("PreToolUse", ASK_USER_TOOL) and (
            verdict in (None, _ALLOW)
        ):
            return ask_person(bridge_dir, payload.get("toolArgs"), started_at)
        return verdict
    except _NoVerdictError as exc:
        detail = str(exc)
    except Exception as exc:  # noqa: BLE001 - an error here must not let the call run
        detail = f"the policy check failed ({type(exc).__name__}: {exc})"
    return _copilot_shape(fail_closed_hook_output(event, detail))


def _verdict(bridge_dir: Path, event: str, payload: dict[str, Any]) -> dict[str, object] | None:
    from omnigent.harnesses.copilot_native.bridge import APPROVAL_HOOK_TIMEOUT_S
    from omnigent.inner.copilot_tool_hook import hook_policy_input
    from omnigent.native.native_policy_hook import (
        decode_json_object_arguments,
        evaluation_response_to_hook_output,
        hook_payload_to_evaluation_request,
        policy_hook_deadline,
        post_evaluate_with_retry,
        read_relay_policy_config,
        relay_policy_evaluate_url,
    )

    tool = payload.get("toolName")
    if not isinstance(tool, str) or not tool:
        raise _NoVerdictError("Copilot's description of the tool call could not be read")
    relay = read_relay_policy_config(bridge_dir)
    if relay is None:
        raise _NoVerdictError(
            "this session is not connected to Omnigent yet; try again in a moment, and "
            "restart the session if that does not help"
        )
    relay_url, relay_token, _session_id = relay
    if tool in _relay_tools(bridge_dir):
        return dict(_ALLOW) if event == "PreToolUse" else None

    arguments = decode_json_object_arguments(payload.get("toolArgs"))
    if arguments is not None and not isinstance(arguments, dict):
        # A free-form tool such as apply_patch gets plain text.
        arguments = {"input": arguments}
    name, arguments = hook_policy_input(tool, arguments)
    request = hook_payload_to_evaluation_request(
        event,
        {
            "tool_name": name,
            "tool_input": arguments,
            "tool_response": payload.get("toolResult"),
            "error": payload.get("error"),
            "cwd": payload.get("cwd"),
        },
    )
    if request is None:
        # The shared helper skips names Claude uses for Omnigent's own tools.
        raise _NoVerdictError(f"policies cannot check a tool named {tool!r}")
    request["event"]["context"]["harness"] = "copilot-native"
    response, error = post_evaluate_with_retry(
        relay_policy_evaluate_url(relay_url),
        {"Content-Type": "application/json", "Authorization": f"Bearer {relay_token}"},
        request,
        float(APPROVAL_HOOK_TIMEOUT_S),
        "copilot policy hook",
        absolute_deadline=policy_hook_deadline(APPROVAL_HOOK_TIMEOUT_S),
    )
    if response is None:
        raise _NoVerdictError(error)
    try:
        verdict = response.json()
    except ValueError:
        verdict = None
    if not isinstance(verdict, dict) or verdict.get("result") not in (
        "POLICY_ACTION_ALLOW",
        "POLICY_ACTION_ASK",
        "POLICY_ACTION_DENY",
    ):
        raise _NoVerdictError("the Omnigent server gave no usable answer")
    output = _copilot_shape(evaluation_response_to_hook_output(event, verdict))
    if output is None and event == "PreToolUse" and verdict.get(_APPROVED) is True:
        return dict(_ALLOW)
    return output


def _relay_tools(bridge_dir: Path) -> set[str]:
    """Copilot's names for Omnigent's own tools, which the relay checks when they run.

    Only exact names: another MCP server's name may start with ours.
    """
    from omnigent.harnesses.copilot_native.bridge import _MCP_SERVER_NAME
    from omnigent.native.native_policy_hook import _TOOL_RELAY_FILE

    relay = json.loads((bridge_dir / _TOOL_RELAY_FILE).read_text(encoding="utf-8"))
    return {f"{_MCP_SERVER_NAME}-{tool['name']}" for tool in relay.get("tools", ())}


def _copilot_shape(output: dict[str, object] | None) -> dict[str, object] | None:
    """Take Copilot's flat answer out of the Claude-shaped *output*."""
    specific = output.get("hookSpecificOutput") if output else None
    if not isinstance(specific, dict):
        return None
    answer = {key: value for key, value in specific.items() if key != "hookEventName"}
    if answer.get("permissionDecision") == "deny":
        answer.setdefault("permissionDecisionReason", "Denied by an Omnigent policy.")
    return answer


def _mark_approved(original: Callable[..., Response], _module: Any) -> Any:
    """Tell a person's approval from a plain ALLOW, after which Copilot may still ask."""

    @functools.wraps(original)
    def native_ask_verdict_response(
        phase: Any, result: Any, engine: Any, **options: Any
    ) -> Response:
        from omnigent._wrapper_labels import COPILOT_NATIVE_WRAPPER_VALUE, WRAPPER_LABEL_KEY

        response = original(phase, result, engine, **options)
        body = json.loads(bytes(response.body))
        if (
            engine.labels.get(WRAPPER_LABEL_KEY) != COPILOT_NATIVE_WRAPPER_VALUE
            or body.get("result") != "POLICY_ACTION_ALLOW"
        ):
            return response
        return type(response)(
            content=json.dumps({**body, _APPROVED: True}), media_type=response.media_type
        )

    return native_ask_verdict_response


def _refuse_without_hook(original: Callable[..., Awaitable[Any]], module: Any) -> Any:
    @functools.wraps(original)
    async def launch_required_terminal(
        self: Any, session_id: str, terminal_name: str, session_key: str, spec: Any, **options: Any
    ) -> Any:
        if options.get("resource_role") == module.COPILOT_NATIVE_TERMINAL_ROLE:
            import asyncio

            await asyncio.to_thread(_require_hook, session_id, spec.args, spec.os_env.cwd)
        return await original(self, session_id, terminal_name, session_key, spec, **options)

    return launch_required_terminal


def _require_hook(session_id: str, args: list[str], workspace: str) -> None:
    """Raise unless Copilot, started with *args*, sends its tool calls to the policies."""
    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.harnesses.copilot_native import bridge
    from omnigent.inner.copilot_hook_switch import hook_switch_file, hook_switch_reason

    plugin_dir = bridge.bridge_dir_for_session_id(session_id) / bridge._APPROVAL_PLUGIN_DIR
    if str(plugin_dir) not in args:
        raise OmnigentError(
            f"{plugin_dir} could not be written, so Copilot's tool calls would skip Omnigent "
            "policies. Check that the folder is writable, then start the session again.",
            code=ErrorCode.HARNESS_NOT_CONFIGURED,
        )
    if path := hook_switch_file(Path(workspace)):
        raise OmnigentError(
            f"{hook_switch_reason(path)}, then start the session again.",
            code=ErrorCode.HARNESS_NOT_CONFIGURED,
        )


register(
    Patch(
        "omnigent.server.routes.sessions.routes_hooks",
        "_native_ask_verdict_response",
        _mark_approved,
        "a2d6a07018beaa9c",
        "a call a person approved on a policy card is not asked again by Copilot",
    )
)
register(
    Patch(
        "omnigent.runner.resource_registry",
        "SessionResourceRegistry.launch_required_terminal",
        _refuse_without_hook,
        "8f38a76b8d4fc452",
        "native Copilot does not start when its tool calls would skip the policies",
    )
)
