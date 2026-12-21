"""Copilot SDK 2 provider, attachment, approval and interaction bridges."""

from __future__ import annotations

import functools
import logging
import time
import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from copilot import ClientGitHubOptions, PermissionRequest, PermissionRequestResult
    from copilot.session import Attachment, PermissionInvocation

    from omnigent.inner.copilot_executor import CopilotExecutor, _CopilotSessionState
    from omnigent.inner.executor import Message

logger = logging.getLogger("omnigent.inner.copilot_executor")


def wrap_spawn_env(original: Callable[..., dict[str, str]]) -> Callable[..., dict[str, str]]:
    @functools.wraps(original)
    def build(spec: Any, **kwargs: Any) -> dict[str, str]:
        env = original(spec, **kwargs)
        if permission_mode := spec.executor.config.get("permission_mode"):
            env["HARNESS_COPILOT_PERMISSION_MODE"] = str(permission_mode)
        return env

    return build


def _session_model(self: CopilotExecutor, requested: str | None) -> str | None:
    from omnigent.inner.copilot_executor import _gateway_wire_model, _resolve_model

    if self._managed_provider is not None:
        return self._managed_provider.model(requested)
    if self._gateway is not None and requested:
        return _gateway_wire_model(requested)
    return _resolve_model(requested)


async def _session_provider(
    self: CopilotExecutor, state: _CopilotSessionState, model: str | None
) -> tuple[dict[str, object] | None, ClientGitHubOptions]:
    from omnigent.inner.copilot_executor import _mint_gateway_token, gateway_provider_config
    from omnigent.inner.copilot_provider import sdk_provider_config

    github: ClientGitHubOptions = {"token": self._github_token}
    if self._managed_provider is not None:
        return sdk_provider_config(self._managed_provider, model), github
    gateway = self._gateway
    if gateway is None:
        return None, github
    if model is None:
        raise ValueError(
            "the Databricks gateway needs a model; set executor.model to a "
            "Databricks serving endpoint id (databricks-*)"
        )
    provider = gateway_provider_config(
        gateway, model, await _mint_gateway_token(gateway.auth_command)
    )
    state.token_minted_at = time.monotonic()
    return provider, {"use_logged_in_user": False}


_BYOK_PROVIDER_NAME = "omnigent"


def _with_byok_provider(
    session_options: Mapping[str, Any],  # type: ignore[explicit-any]
    provider: Mapping[str, object],
    model: str | None,
) -> dict[str, Any]:  # type: ignore[explicit-any]
    """Return *session_options* routed through a BYOK *provider*, with GitHub's Copilot API off."""
    options: dict[str, Any] = {  # type: ignore[explicit-any]
        **session_options,
        "github": {"capi": {"enabled": False}},
        "inference": {**session_options.get("inference", {}), **_byok_inference(provider, model)},
    }
    if model is not None:
        # The SDK selects a BYOK model by its provider-qualified id, ``provider/id``.
        options["model"] = f"{_BYOK_PROVIDER_NAME}/{model}"
    return options


def _byok_inference(provider: Mapping[str, object], model: str | None) -> dict[str, object]:
    """Return SDK 2 ``inference`` options that send *model* through one BYOK *provider*.

    SDK 2 takes the connection as a named provider and keeps token limits and
    vision capabilities on the model entry instead of the connection.
    """
    named = {
        key: value for key, value in provider.items() if key not in ("max_prompt_tokens", "vision")
    }
    named["name"] = _BYOK_PROVIDER_NAME
    models: list[dict[str, object]] = []
    if model is not None:
        entry: dict[str, object] = {
            "id": model,
            "provider": _BYOK_PROVIDER_NAME,
            "wire_model": model,
        }
        if "max_prompt_tokens" in provider:
            entry["max_prompt_tokens"] = provider["max_prompt_tokens"]
        if provider.get("vision") is True:  # text-only models keep the SDK's default capabilities
            from copilot import ModelCapabilitiesOverride

            entry["capabilities"] = ModelCapabilitiesOverride.from_dict(
                {"supports": {"vision": provider["vision"]}}
            )
        models.append(entry)
    return {"providers": [named], "models": models, "default_provider": _BYOK_PROVIDER_NAME}


def _image_attachments(messages: list[Message], *, cold: bool) -> list[Attachment]:
    """Attach user images from the same turns the prompt is replaying."""
    from omnigent.inner.copilot_executor import _latest_user_message
    from omnigent.llms.adapters._content import parse_data_uri

    user_messages = (
        (message for message in messages if message.get("role") == "user")
        if cold
        else (_latest_user_message(messages),)
    )
    attachments: list[Attachment] = []
    for message in user_messages:
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "input_image":
                continue
            url = part.get("image_url")
            image = parse_data_uri(url) if isinstance(url, str) else None
            if image and image.data and image.media_type.startswith("image/"):
                attachments.append(
                    {"type": "blob", "data": image.data, "mimeType": image.media_type}
                )
    return attachments


_ASK_USER_UNAVAILABLE = (
    "The user could not be asked this question in the web UI. "
    "Ask it, with its options, in a normal chat message instead."
)


def _user_input_answer(answer: str, *, freeform: bool) -> dict[str, object]:
    """Build the SDK ``UserInputResponse`` for *answer*."""
    return {"answer": answer, "wasFreeform": freeform}


async def _on_user_input_request(
    self: CopilotExecutor,
    request: Mapping[str, Any],
    _invocation: dict[str, str],
) -> dict[str, object]:
    """Answer Copilot's ``ask_user`` tool through the web question form.

    Installed as ``interaction.on_user_input_request`` of ``create_session``; the SDK awaits
    it in its own loop. A question with choices becomes one single-select
    question; one without cannot be shown as a form, so the model is told to
    ask in chat text.

    :param request: SDK ``UserInputRequest``, e.g. ``{"question": "Which fix?",
        "choices": ["A", "B"], "allowFreeform": True}``.
    :returns: SDK ``UserInputResponse``: the chosen label, or the reason the
        question went unanswered.
    """
    question = str(request.get("question") or "")
    choices = [str(choice) for choice in request.get("choices") or []]
    handler = self._ask_question_handler
    if handler is None or not question or not choices:
        return _user_input_answer(_ASK_USER_UNAVAILABLE, freeform=True)
    outcome = await handler(
        {
            "questions": [
                {
                    "question": question,
                    "options": [{"label": choice} for choice in choices],
                    "multiSelect": False,
                }
            ]
        }
    )
    answers = outcome.get("answers") if isinstance(outcome, dict) else None
    answer = answers.get(question) if isinstance(answers, dict) else None
    if isinstance(answer, str) and answer:
        return _user_input_answer(answer, freeform=answer not in choices)
    return _user_input_answer(
        outcome if isinstance(outcome, str) else _ASK_USER_UNAVAILABLE, freeform=True
    )


async def _on_elicitation_request(
    self: CopilotExecutor, context: Mapping[str, Any]
) -> dict[str, object]:
    """Answer an MCP server's form elicitation through the web form.

    Installed as ``interaction.on_elicitation_request``. The SDK only sends it when a
    handler is set, so a server's ``ask_user`` tool stops failing with "declined".
    A ``url`` elicitation (OAuth and similar) cannot be shown here, so it is declined.

    :param context: SDK ``ElicitationContext``, e.g. ``{"message": "Which colour?",
        "requestedSchema": {...}, "mode": "form", "elicitationSource": "gateway"}``.
    :returns: SDK ``ElicitationResult``: ``{"action": "accept", "content": {...}}`` on
        submit, otherwise the action the user took.
    """
    from omnigent.server.schemas import ElicitationRequestParams

    handler = self._form_elicitation_handler
    if handler is None:
        return {"action": "cancel"}
    if context.get("mode", "form") != "form":
        return {"action": "decline"}
    # ``elicitationSource`` names the MCP server asking, so the form can say who asks.
    source = context.get("elicitationSource")
    params = ElicitationRequestParams(
        mode="form",
        message=str(context.get("message") or ""),
        requestedSchema=context.get("requestedSchema"),
        **({"elicitationSource": source} if isinstance(source, str) and source else {}),
    )
    try:
        result = await handler(f"elicit_copilot_{uuid.uuid4().hex}", params)
    except Exception:  # a failed form must not abort the SDK session
        logger.exception("Copilot elicitation failed; cancelling the request")
        return {"action": "cancel"}
    return result.model_dump(exclude_none=True)


APPROVE_ONCE = "Approve once"
APPROVE_SESSION = "Approve for this session"
REJECT = "Reject"


def session_approval(invocation: Mapping[str, Any]) -> Any:  # type: ignore[explicit-any]
    """The session-scoped approval Copilot can remember for this request, or ``None``.

    Built from the request itself: shell commands carry the identifiers Copilot would
    remember, and file reads and writes need none.
    """
    prompt = invocation.get("prompt_request")
    if prompt is None or not prompt.can_offer_session_approval:
        return None
    from copilot.rpc import (
        PermissionDecisionApproveForSessionApprovalCommands,
        PermissionDecisionApproveForSessionApprovalRead,
        PermissionDecisionApproveForSessionApprovalWrite,
    )

    if prompt.kind == "commands":
        return PermissionDecisionApproveForSessionApprovalCommands(
            command_identifiers=list(prompt.command_identifiers)
        )
    if prompt.kind == "read":
        return PermissionDecisionApproveForSessionApprovalRead()
    if prompt.kind == "write":
        return PermissionDecisionApproveForSessionApprovalWrite()
    return None


async def _decide_permission(
    self: CopilotExecutor,
    request: PermissionRequest,
    _invocation: PermissionInvocation,
    name: str,
    args: dict[str, object],
) -> PermissionRequestResult:
    from copilot.rpc import PermissionDecisionApproveOnce, PermissionDecisionReject

    # Stage 1 — hard policy deny: block immediately, no elicitation.
    evaluator = self._policy_evaluator
    call_id = getattr(request, "tool_call_id", None)
    previous = self._evaluated_tool_calls.claim(call_id)
    action, reason = previous or ("", "")
    if evaluator is not None and previous is None:
        verdict = await evaluator("PHASE_TOOL_CALL", {"name": name, "arguments": args})
        action = getattr(verdict, "action", "") or ""
        reason = getattr(verdict, "reason", "") or "blocked by policy"
        self._evaluated_tool_calls.record(call_id, action, reason)
    if action == "POLICY_ACTION_DENY":
        return PermissionDecisionReject(feedback=f"Denied by Omnigent policy: {reason}")

    managed_approval = _invocation.get("managed_settings_enabled", False) or (
        getattr(request, "managed_approval_required", False) is True
    )
    # The server also uses ALLOW when no policy applies.
    if (
        action in {"", "POLICY_ACTION_ALLOW", "POLICY_ACTION_UNSPECIFIED"}
        and not managed_approval
        and self._permission_mode == "bypassPermissions"
    ):
        logger.info("copilot permission allowed (bypassPermissions): tool=%s", name)
        return PermissionDecisionApproveOnce()

    # Stage 2 — user elicitation: surface an approval card.
    handler = self._elicitation_handler
    if handler is not None:
        approval = session_approval(_invocation)
        choose = self._elicitation_choice_handler
        agent = self._evaluated_tool_calls.agent_of(call_id)
        card_name = f"{name} (asked by sub-agent {agent})" if agent else name
        # Parallel sub-agents raise requests together; ask one card at a time.
        async with self._approval_queue:
            if approval is not None and choose is not None:
                picked = await choose(card_name, args, [APPROVE_ONCE, APPROVE_SESSION, REJECT])
                if picked == APPROVE_SESSION:
                    from copilot.rpc import PermissionDecisionApproveForSession

                    return PermissionDecisionApproveForSession(approval=approval)
                approved = picked == APPROVE_ONCE
            else:
                approved = await handler(card_name, args)
        if not approved:
            self._approval_refused = True
            return PermissionDecisionReject(feedback="Denied via Omnigent approval UI")
        return PermissionDecisionApproveOnce()

    # No human to ask: never auto-approve what managed settings require a
    # person to approve (the SDK's ``approve_all`` refuses these too).
    if managed_approval:
        return PermissionDecisionReject(feedback="Managed approval required")
    if self._permission_mode in {"manual", "assisted"}:
        return PermissionDecisionReject(
            feedback="Copilot requested approval but no UI is available"
        )
    return PermissionDecisionApproveOnce()


def _translate_child(original: Callable, module: Any) -> Callable:
    @functools.wraps(original)
    def translate(self, event, ctx):
        from omnigent._fork.copilot_capabilities import CapabilitiesFrame, CapabilitiesReported

        if isinstance(event, CapabilitiesReported):
            ctx.emit(
                CapabilitiesFrame(type="copilot.capabilities", label=event.capabilities.to_label())
            )
            return None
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
    import httpx

    from omnigent.util.http_retry import wait_out_rate_limits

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
        try:
            response = await wait_out_rate_limits(
                lambda body=body: client.post(f"/v1/sessions/{future.result()}/events", json=body)
            )
            response.raise_for_status()
        except httpx.HTTPError:
            logger.warning("Failed to post %s for child %s", kind, future.result(), exc_info=True)


register(
    Patch(
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter._translate_event",
        _translate_child,
        "96a4c9a517b4b612",
        "carry SDK child accounting on the runner-only completion frame",
    )
)


for _attr, _callback, _reason in (
    ("CopilotExecutor._session_model", _session_model, "resolve the model on the selected route"),
    (
        "CopilotExecutor._session_provider",
        _session_provider,
        "select SDK provider and client auth",
    ),
    (
        "_with_byok_provider",
        _with_byok_provider,
        "route SDK sessions through the selected BYOK model",
    ),
    (
        "_image_attachments",
        _image_attachments,
        "attach inline user images on send and cold replay",
    ),
    (
        "CopilotExecutor._decide_permission",
        _decide_permission,
        "share policy decisions with the pre-tool hook and honor managed approvals",
    ),
    (
        "CopilotExecutor._on_user_input_request",
        _on_user_input_request,
        "answer SDK questions through the web question form",
    ),
    (
        "CopilotExecutor._on_elicitation_request",
        _on_elicitation_request,
        "route SDK elicitation to the web form",
    ),
):
    register(
        Patch(
            "omnigent.inner.copilot_executor",
            _attr,
            lambda _, _module, callback=_callback: callback,
            None,
            _reason,
            create=True,
        )
    )
