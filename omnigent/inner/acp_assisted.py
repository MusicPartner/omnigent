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

from omnigent._fork.copilot_modes import (
    MODE_REFUSAL,
    applicable_permission,
    enrolled,
    execution_mode,
    starts_with_mode_command,
    starts_with_slash,
)
from omnigent.inner.acp_copilot_policy_hook import (
    GATE_REVIEW_SECONDS,
    HookUnavailableError,
    is_copilot_command,
    release_executor_lease,
)
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate
from omnigent.inner.executor import ExecutorError, ExecutorEvent, TurnComplete

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor
    from omnigent.runtime.harnesses._scaffold import PolicyVerdictPayload

logger = logging.getLogger(__name__)

# `/permissions` and the `mode` option were captured on this release.
_MIN_VERSION = (1, 0, 129)
_ACP_MODE_PREFIX = "https://agentclientprotocol.com/protocol/session-modes#"


def selected(executor: Any) -> str | None:
    """The Copilot CLI session's permission mode: allow-all only when the server enrolled it."""
    config = executor._config
    if is_copilot_command(config.command):
        return applicable_permission(getattr(config, "permission_mode", None))
    return None


def applied(executor: Any) -> str | None:
    """The mode the session is set to and confirmed in; a spec's manual is left as it was."""
    mode = selected(executor)
    return None if mode == "manual" and not enrolled() else mode


def gated(executor: Any) -> bool:
    """Whether every tool call must reach the policy hook: any mode but manual in agent mode."""
    mode = selected(executor)
    return mode is not None and (mode != "manual" or execution_mode() in ("plan", "autopilot"))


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
        """Decide one tool call; policy evaluation and the card must end before the CLI's hook."""
        try:
            async with asyncio.timeout(GATE_REVIEW_SECONDS):
                return await self._decide(payload)
        except TimeoutError:
            return {
                "permissionDecision": "deny",
                "permissionDecisionReason": "The approval was not answered in time",
            }

    async def _decide(self, payload: object) -> dict[str, object] | None:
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
            if await _review(getattr(self._owner, "_elicitation_handler", None), name, arguments):
                return None
        if action in ("POLICY_ACTION_ALLOW", "POLICY_ACTION_UNSPECIFIED"):
            # An explicit hook allow would bypass the CLI's own safety judge.
            return None
        return {
            **denied,
            "permissionDecisionReason": getattr(verdict, "reason", "")
            or "Denied by Omnigent policy",
        }


async def _review(reviewer: Any, name: str, arguments: dict) -> bool:
    """Whether the card was approved; no reviewer or an error is a refusal."""
    if reviewer is None:
        return False
    try:
        return bool(await reviewer(name, arguments))
    except Exception:  # noqa: BLE001 - a card that cannot be shown approves nothing
        return False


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
        if applied(self) is None:
            return await original(self)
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
            release_executor_lease(self)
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
    executor._copilot_internal_prompt = True
    try:
        reply = await original(
            executor,
            "session/prompt",
            {"sessionId": session_id, "prompt": [{"type": "text", "text": command}]},
        )
    finally:
        executor._copilot_internal_prompt = False
    if "error" in reply:
        raise HookUnavailableError(f"Copilot ACP rejected {command}: {reply['error']}")
    text: list[str] = []
    others: list[dict] = []
    while not executor._queue.empty():
        message = executor._queue.get_nowait()
        update = (message.get("params") or {}).get("update") or {}
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            text.append((update.get("content") or {}).get("text") or "")
        elif kind == "config_option_update":
            executor._note_config_options(update.get("configOptions"))
        else:
            others.append(message)
    for message in others:
        executor._queue.put_nowait(message)
    return "".join(text)


async def _require_confirmed(
    executor: Any, original: Callable, session_id: str, mode: str, command: str | None = None
) -> None:
    if command:
        await _command_reply(executor, original, session_id, command)
    shown = await _command_reply(executor, original, session_id, "/permissions show")
    if not policy_confirms(mode, shown):
        raise HookUnavailableError(
            f"Copilot ACP did not confirm {mode} permissions; it reported {shown.strip()!r}."
        )


async def _select_mode(executor: Any, call: Callable, session_id: str, value: str) -> list[dict]:
    """Send the ``mode`` option and return the options the CLI answers with; none on an error."""
    change = await call(
        executor,
        "session/set_config_option",
        {"sessionId": session_id, "configId": "mode", "value": value},
    )
    return change.get("result", {}).get("configOptions") or []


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
        options = await _select_mode(executor, original, result["sessionId"], value)
        if not any(o.get("id") == "mode" and o.get("currentValue") == value for o in options):
            raise HookUnavailableError(f"Copilot ACP did not confirm the {execution} mode.")
        result["configOptions"] = options
    if execution != "agent":
        # Autopilot is described as enabling allow-all, so read the permissions again.
        await _require_confirmed(executor, original, result["sessionId"], mode)


def wrap_rpc(original: Callable) -> Callable:
    @functools.wraps(original)
    async def rpc(self: Any, method: str, params: dict, *args: Any, **kwargs: Any) -> dict:
        reply = await original(self, method, params, *args, **kwargs)
        if method != "session/new" or "error" in reply or not (mode := applied(self)):
            return reply
        result = reply["result"]
        await _require_confirmed(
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


class ModeCommandRefused(Exception):
    """The outgoing prompt starts with a command that changes the session's modes."""


def wrap_send(original: Callable) -> Callable:
    """Refuse a Copilot prompt, system prompt included, that starts with a mode command."""

    @functools.wraps(original)
    async def send(self: Any, msg: dict) -> None:
        if (
            msg.get("method") == "session/prompt"
            and not getattr(self, "_copilot_internal_prompt", False)
            and is_copilot_command(self._config.command)
        ):
            blocks = (msg.get("params") or {}).get("prompt") or []
            first = blocks[0] if blocks and isinstance(blocks[0], dict) else {}
            # The prompt starts with the system prompt on a new session, else the user's text.
            text = first.get("text") or ""
            if starts_with_mode_command(text):
                raise ModeCommandRefused
            self._copilot_slash_turn = starts_with_slash(text)
            # Only a report made after this command shows where the CLI is now.
            self._copilot_mode_value = None
        await original(self, msg)

    return send


async def _call_rpc(executor: Any, method: str, params: dict) -> dict:
    return await executor._rpc(method, params)


def note_mode(executor: Any, options: list) -> None:
    """Keep the execution mode the CLI last reported, whichever path brought the report."""
    for option in options:
        if isinstance(option, dict) and option.get("id") == "mode":
            executor._copilot_mode_value = option.get("currentValue")


async def _require_execution(executor: Any, execution: str) -> None:
    """Stop unless the CLI is in *execution* mode: by its last report, else by asking it."""
    expected = f"{_ACP_MODE_PREFIX}{execution}"
    if getattr(executor, "_copilot_mode_value", None) is None:
        # No report followed the slash command, so ask: the answer must name the mode.
        options = await _select_mode(executor, _call_rpc, executor._session_id, expected)
        if options:
            executor._note_config_options(options)
    if getattr(executor, "_copilot_mode_value", None) != expected:
        raise HookUnavailableError(f"Copilot ACP is not in the {execution} mode any more.")


async def _require_unchanged(executor: Any) -> None:
    """Stop when a slash command moved the session out of its permission or execution mode."""
    mode = applied(executor)
    if mode is None:
        return
    # This also reads reports that arrived after the command's reply.
    await _require_confirmed(executor, _call_rpc, executor._session_id, mode)
    if execution := execution_mode():
        await _require_execution(executor, execution)


def wrap_run_turn(
    original: Callable[..., AsyncGenerator[ExecutorEvent, None]],
) -> Callable[..., AsyncGenerator[ExecutorEvent, None]]:
    """Refuse a Copilot turn that changes the modes, and check the modes after a slash command."""

    @functools.wraps(original)
    async def run_turn(
        self: Any, messages: list, *args: Any, **kwargs: Any
    ) -> AsyncGenerator[ExecutorEvent, None]:
        sent_before = self._system_prompt_sent
        self._copilot_slash_turn = False
        turn = original(self, messages, *args, **kwargs)
        try:
            async for event in turn:
                if isinstance(event, TurnComplete) and self._copilot_slash_turn:
                    try:
                        await _require_unchanged(self)
                    except (HookUnavailableError, TimeoutError) as exc:
                        # The next turn starts a fresh process in the requested modes.
                        await self.close()
                        yield ExecutorError(message=f"A slash command changed the modes: {exc}")
                        return
                yield event
        except ModeCommandRefused:
            self._system_prompt_sent = sent_before
            self._pending.pop(self._active_prompt_request_id, None)
            self._active_prompt_request_id = None
            yield ExecutorError(message=MODE_REFUSAL)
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


def _drop_autopilot(executor: Any, params: dict) -> None:
    """Offer autopilot only with the policy hook and only when nothing else lets the call go on.

    The pick is by kind first, so an autopilot option left in the list could win over an
    interactive option of another kind.
    """
    options = [o for o in params.get("options") or [] if isinstance(o, dict)]

    def autopilot(option: dict) -> bool:
        return "autopilot" in f"{option.get('optionId')} {option.get('name')}".lower()

    other_way = any("allow" in str(o.get("kind")) and not autopilot(o) for o in options)
    keep = gated(executor) and not other_way
    if "options" in params:
        params["options"] = [o for o in options if keep or not autopilot(o)]


def wrap_response(original: Callable) -> Callable:
    @functools.wraps(original)
    async def respond(self: Any, request: dict) -> None:
        if request.get("method") == "session/request_permission" and is_copilot_command(
            self._config.command
        ):
            _drop_autopilot(self, request.get("params") or {})
        if request.get("method") != "session/request_permission" or selected(self) != "assisted":
            await original(self, request)
            return
        # The judge has deferred to a human. Never turn that into an approval.
        result = reject_once(self, request.get("params") or {})
        await self._send({"jsonrpc": "2.0", "id": request["id"], "result": result})

    return respond
