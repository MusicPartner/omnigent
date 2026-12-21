"""ACP assisted review and Copilot CLI permission and execution modes."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import logging
import re
import subprocess
import sys
from collections.abc import AsyncGenerator, Callable
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_modes import PERMISSION_MODES, execution_mode
from omnigent.inner.acp_copilot_policy_hook import HookUnavailableError, is_copilot_command
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate
from omnigent.inner.executor import ExecutorError, ExecutorEvent

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor
    from omnigent.runtime.harnesses._scaffold import PolicyVerdictPayload

logger = logging.getLogger(__name__)

# `/permissions` and the `mode` option were captured on this release.
_MIN_VERSION = (1, 0, 129)
# Slash commands that change what a session may do; a turn must not send them.
_MODE_COMMANDS = frozenset({"/permissions", "/allow-all", "/yolo", "/autopilot", "/add-dir"})
_ACP_MODE_PREFIX = "https://agentclientprotocol.com/protocol/session-modes#"


def selected(executor: Any) -> str | None:
    config = executor._config
    mode = getattr(config, "permission_mode", None)
    if mode in PERMISSION_MODES and is_copilot_command(config.command):
        return mode
    return None


def gated(executor: Any) -> bool:
    """Whether every tool call must reach the policy hook: any mode but manual, or autopilot."""
    mode = selected(executor)
    return mode is not None and (mode != "manual" or execution_mode() == "autopilot")


def check_version(binary: str) -> None:
    message = "Copilot ACP permission modes require GitHub Copilot CLI >= 1.0.129."
    try:
        result = subprocess.run(
            [binary, "--version"], capture_output=True, text=True, timeout=15, check=True
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HookUnavailableError(message) from exc
    version = re.search(r"\b(\d+)\.(\d+)\.(\d+)(?=\.?\s|\.?$)", result.stdout)
    if not version or tuple(map(int, version.groups())) < _MIN_VERSION:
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
        if action == "POLICY_ACTION_ASK":
            # A person decides when one is attached; with no reviewer the ask is denied.
            reviewer = getattr(self._owner, "_elicitation_handler", None)
            if reviewer is not None and await reviewer(name, arguments):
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
        if not gated(self):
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


# The CLI 1.0.129 switches permissions through slash commands sent as a prompt.
_SLASH_ARGUMENT = {"manual": "default", "assisted": "assisted", "allow-all": "allow-all"}
_POLICY_PREFIX = "Permission policy:"
# Compared after lower-casing and replacing every non-letter run with one space.
_POLICY_LABELS = {
    "manual": "manual approval",
    "assisted": "assisted permissions",
    "allow-all": "allow all",
}


def policy_confirms(mode: str, reply: str) -> bool:
    """Whether a ``/permissions show`` reply reports *mode*; any other status is no evidence."""
    status = re.sub(r"[^a-z]+", " ", reply.partition(_POLICY_PREFIX)[2].lower()).strip()
    return status.startswith(_POLICY_LABELS[mode])


async def _command_reply(executor: Any, original: Callable, session_id: str, command: str) -> str:
    """Send a slash command as a prompt and return the agent message text it produced."""
    reply = await original(
        executor,
        "session/prompt",
        {"sessionId": session_id, "prompt": [{"type": "text", "text": command}]},
    )
    if "error" in reply:
        raise HookUnavailableError(f"Copilot ACP rejected {command}: {reply['error']}")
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


async def _require_permission(
    executor: Any, original: Callable, session_id: str, mode: str, command: str | None = None
) -> None:
    if command:
        await _command_reply(executor, original, session_id, command)
    shown = await _command_reply(executor, original, session_id, "/permissions show")
    if not policy_confirms(mode, shown):
        raise HookUnavailableError(
            f"Copilot ACP did not confirm {mode} permissions; it reported {shown.strip()!r}."
        )


async def _set_execution(
    executor: Any, original: Callable, result: dict, mode: str, execution: str
) -> None:
    """Select the execution mode, confirm it, and confirm it did not change the permissions."""
    value = f"{_ACP_MODE_PREFIX}{execution}"
    option = next(
        (
            o
            for o in result.get("configOptions") or []
            if isinstance(o, dict) and o.get("id") == "mode"
        ),
        {},
    )
    if option.get("currentValue") != value:
        change = await original(
            executor,
            "session/set_config_option",
            {"sessionId": result["sessionId"], "configId": "mode", "value": value},
        )
        options = change.get("result", {}).get("configOptions") or []
        if not any(o.get("id") == "mode" and o.get("currentValue") == value for o in options):
            raise HookUnavailableError(f"Copilot ACP did not confirm the {execution} mode.")
    if execution != "agent":
        # Autopilot is described as enabling allow-all, so read the permissions again.
        await _require_permission(executor, original, result["sessionId"], mode)


def wrap_rpc(original: Callable) -> Callable:
    @functools.wraps(original)
    async def rpc(self: Any, method: str, params: dict, *args: Any, **kwargs: Any) -> dict:
        reply = await original(self, method, params, *args, **kwargs)
        if method != "session/new" or "error" in reply or not (mode := selected(self)):
            return reply
        result = reply["result"]
        await _require_permission(
            self, original, result["sessionId"], mode, f"/permissions {_SLASH_ARGUMENT[mode]}"
        )
        if execution := execution_mode():
            await _set_execution(self, original, result, mode, execution)
        logger.info(
            "copilot acp session %s runs with %s permissions and %s mode",
            result["sessionId"],
            mode,
            execution or "default",
        )
        return reply

    return rpc


def _mode_command(executor: Any, messages: list) -> str | None:
    """The permission-changing slash command the latest user message starts with, if any."""
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content", "")
            if isinstance(content, list):
                content = executor._text_from_blocks(content, emit_image_marker=False)
            words = content.split(None, 1) if isinstance(content, str) else []
            return words[0].lower() if words and words[0].lower() in _MODE_COMMANDS else None
    return None


def wrap_run_turn(
    original: Callable[..., AsyncGenerator[ExecutorEvent, None]],
) -> Callable[..., AsyncGenerator[ExecutorEvent, None]]:
    """Refuse a Copilot turn that tries to change the session's permission or execution mode."""

    @functools.wraps(original)
    async def run_turn(
        self: Any, messages: list, *args: Any, **kwargs: Any
    ) -> AsyncGenerator[ExecutorEvent, None]:
        is_copilot = is_copilot_command(self._config.command)
        command = _mode_command(self, messages) if is_copilot else None
        if command:
            yield ExecutorError(
                message=f"{command} is not available in a turn: the permission and execution "
                "modes are chosen when the session is created."
            )
            return
        turn = original(self, messages, *args, **kwargs)
        try:
            async for event in turn:
                yield event
        finally:
            await turn.aclose()

    return run_turn


# The policy feedback of the permission request being decided in this task.
_FEEDBACK: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "copilot_policy_feedback", default=None
)


def permission_action(_params: dict, verdict: PolicyVerdictPayload) -> str | None:
    action = getattr(verdict, "action", None)
    rejected = action == "POLICY_ACTION_DENY" and getattr(verdict, "data", None) == {
        "unattended_rejection": True
    }
    _FEEDBACK.set(verdict.reason if rejected else None)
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
    feedback = _FEEDBACK.get()
    _FEEDBACK.set(None)
    if feedback:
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
