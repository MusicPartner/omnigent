"""ACP assisted review and Copilot CLI permission controls."""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import subprocess
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent.inner.acp_copilot_policy_hook import HookUnavailableError, is_copilot_command
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor
    from omnigent.runtime.harnesses._scaffold import PolicyVerdictPayload

logger = logging.getLogger(__name__)


def selected(executor: Any) -> str | None:
    config = executor._config
    mode = getattr(config, "permission_mode", None)
    if mode in ("manual", "assisted", "allow-all") and is_copilot_command(config.command):
        return mode
    return None


def check_version(binary: str) -> None:
    message = "Copilot ACP permission modes require GitHub Copilot CLI >= 1.0.105."
    try:
        result = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=15, check=True
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HookUnavailableError(message) from exc
    version = re.search(r"\b(\d+)\.(\d+)\.(\d+)(?=\.?\s|\.?$)", result.stdout)
    if not version or tuple(map(int, version.groups())) < (1, 0, 105):
        raise HookUnavailableError(message)


class AssistedGate(CodexPolicyGate):
    """Reuse the authenticated loopback transport, not Codex's hook dialect."""

    def environment(self) -> dict[str, str]:
        return {
            "OMNIGENT_ACP_GATE_PORT": str(self.port),
            "OMNIGENT_ACP_GATE_TOKEN": self._token,
            "OMNIGENT_ACP_PYTHON": sys.executable,
        }

    async def decide(self, payload: object) -> dict[str, object] | None:
        from omnigent.inner.copilot_tool_hook import hook_policy_input

        denied: dict[str, object] = {
            "permissionDecision": "deny",
            "permissionDecisionReason": "Copilot policy check failed",
        }
        if not isinstance(payload, dict) or not payload.get("toolName"):
            return denied
        name, arguments = hook_policy_input(payload["toolName"], payload.get("toolArgs"))
        try:
            evaluator = getattr(self._owner, "_policy_evaluator", None)
            if evaluator is None:
                return denied
            verdict = await evaluator("PHASE_TOOL_CALL", {"name": name, "arguments": arguments})
        except Exception:  # noqa: BLE001
            return denied
        action = getattr(verdict, "action", None)
        if action == "POLICY_ACTION_ASK" and selected(self._owner) == "allow-all":
            # Allow-all has no CLI prompt left, so the card is the only approval.
            handler = getattr(self._owner, "_elicitation_handler", None)
            if handler is not None and await handler(name, arguments):
                return None
        if action in ("POLICY_ACTION_ALLOW", "POLICY_ACTION_UNSPECIFIED"):
            # An explicit hook allow would bypass the CLI's own safety judge.
            return None
        return {
            **denied,
            "permissionDecisionReason": getattr(verdict, "reason", "")
            or "Denied by Omnigent policy",
        }


def wrap_start(original: Callable) -> Callable:
    @functools.wraps(original)
    async def start(self: Any) -> None:
        mode = selected(self)
        if mode is None:
            return await original(self)
        if any(
            arg.startswith(("--allow-all", "--yolo", "--allow-tool", "--assisted-approval"))
            for arg in self._argv[1:]
        ):
            raise HookUnavailableError("Copilot ACP permission mode conflicts with launch flags.")
        await asyncio.to_thread(check_version, self._argv[0])
        if mode == "manual":
            return await original(self)
        if gate := getattr(self, "_copilot_gate", None):
            gate.close()
        self._copilot_gate = AssistedGate(self)
        await self._copilot_gate.start()
        try:
            await original(self)
        except BaseException:
            self._copilot_gate.close()
            raise

    return start


def wrap_close(original: Callable) -> Callable:
    @functools.wraps(original)
    async def close(self: Any) -> None:
        try:
            await original(self)
        finally:
            if gate := getattr(self, "_copilot_gate", None):
                gate.close()

    return close


def wrap_rpc(original: Callable) -> Callable:
    @functools.wraps(original)
    async def rpc(self: Any, method: str, params: dict, *args: Any, **kwargs: Any) -> dict:
        reply = await original(self, method, params, *args, **kwargs)
        if method != "session/new" or "error" in reply or not (mode := selected(self)):
            return reply
        session_id = reply["result"]["sessionId"]
        await _command_reply(self, original, session_id, f"/permissions {_SLASH_ARGUMENT[mode]}")
        shown = await _command_reply(self, original, session_id, "/permissions show")
        if not policy_confirms(mode, shown):
            raise HookUnavailableError(
                f"Copilot ACP did not confirm {mode} permissions; it reported {shown.strip()!r}."
            )
        self._copilot_permission = mode
        logger.info("copilot acp session %s runs with %s permissions", session_id, mode)
        return reply

    return rpc


# The CLI switches permissions through slash commands sent as a prompt.
_SLASH_ARGUMENT = {"manual": "default", "assisted": "assisted", "allow-all": "allow-all"}
_POLICY_PREFIX = "Permission policy:"
_POLICY_LABELS = {"manual": "Manual Approval", "assisted": "Assisted Permissions"}


def policy_confirms(mode: str, reply: str) -> bool:
    """Whether a ``/permissions show`` reply reports *mode*.

    Manual and assisted need their own label; allow-all is any other policy line.
    """
    status = reply.partition(_POLICY_PREFIX)[2].strip()
    if mode in _POLICY_LABELS:
        return status.startswith(_POLICY_LABELS[mode])
    return bool(status) and not status.startswith(tuple(_POLICY_LABELS.values()))


async def _command_reply(executor: Any, original: Callable, session_id: str, command: str) -> str:
    """Send a slash command as a prompt and return the agent message text it produced."""
    reply = await original(
        executor,
        "session/prompt",
        {"sessionId": session_id, "prompt": [{"type": "text", "text": command}]},
    )
    if "error" in reply:
        error = reply["error"]
        raise HookUnavailableError(f"Copilot ACP rejected {command}: {error}")
    text: list[str] = []
    others: list[dict] = []
    while not executor._queue.empty():
        message = executor._queue.get_nowait()
        update = (message.get("params") or {}).get("update") or {}
        if update.get("sessionUpdate") == "agent_message_chunk":
            text.append((update.get("content") or {}).get("text") or "")
        else:
            others.append(message)
    for message in others:
        executor._queue.put_nowait(message)
    return "".join(text)


# Local to one request; a JSON key from the agent cannot impersonate it.
_FEEDBACK = object()


def permission_action(params: dict, verdict: PolicyVerdictPayload) -> str | None:
    action = getattr(verdict, "action", None)
    if action == "POLICY_ACTION_DENY" and getattr(verdict, "data", None) == {
        "unattended_rejection": True
    }:
        params[_FEEDBACK] = verdict.reason
    return action


def reject_once(executor: AcpExecutor, params: dict) -> dict:
    options = [
        o
        for o in params.get("options") or []
        if isinstance(o, dict) and o.get("kind") == "reject_once" and o.get("optionId")
    ]
    return executor._permission_outcome({"options": options}, allow=False)


def permission_result(
    executor: AcpExecutor, params: dict, allow: bool, option_id: str | None
) -> dict:
    if feedback := params.pop(_FEEDBACK, None):
        return {**reject_once(executor, params), "_meta": {"ai.omnigent/policyFeedback": feedback}}
    return executor._permission_outcome(params, allow=allow, option_id=option_id)


def wrap_response(original: Callable) -> Callable:
    @functools.wraps(original)
    async def respond(self: Any, request: dict) -> None:
        if request.get("method") != "session/request_permission" or selected(self) != "assisted":
            await original(self, request)
            return
        # The judge has deferred to a human. Never turn that into an approval.
        result = reject_once(self, request.get("params") or {})
        await self._send({"jsonrpc": "2.0", "id": request["id"], "result": result})

    return respond
