"""The policy gate of a Copilot CLI (ACP) session.

The CLI's prompt hook tells it over HTTP that the hooks of the session's plugin run. The CLI's
tool hook also sends it every tool call before Copilot's own review, and what each call gave.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import secrets
import sys
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, TypeAlias

from omnigent.inner.acp_copilot_policy_hook import (
    GATE_PORT_ENV,
    GATE_REVIEW_SECONDS,
    ask_about,
    asks_person,
    drop_plugin,
    forget_plan_submission,
    gate_call,
    lost_hook,
    note_accepted,
    note_judged,
    note_plan_submission,
    note_prompt_hook,
    policy_turn,
)
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate
from omnigent.runtime.tool_events import PolicyCard, PolicyToolCall, tool_event_port

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor

logger = logging.getLogger(__name__)

_FAILED = "GitHub Copilot policy check failed"
_STILL_WAITS_S = 5.0
# For a call of our own tool, by its bare name: what a refusal says when a person decides about it
# whatever the permission mode, else ``None``.
OwnToolQuestion: TypeAlias = "Callable[[str, dict[str, Any]], str | None]"


class AssistedGate(CodexPolicyGate):
    """Reuse the authenticated loopback transport, not Codex's hook dialect."""

    def __init__(self, owner: object, question: OwnToolQuestion | None = None) -> None:
        super().__init__(owner)
        self._question = question
        # Its own: the plugin's file names it, and it must not open what approves a call.
        self._prompt_token = secrets.token_urlsafe(32)

    def prompt_hook(self, timeout_s: int) -> dict[str, object]:
        """The plugin's hook for prompts and calls that ended: no program starts for it."""
        return {
            "type": "http",
            "url": f"http://127.0.0.1:{self.port}/prompt",
            "headers": {"Authorization": f"Bearer {self._prompt_token}"},
            "timeoutSec": timeout_s,
        }

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, begun: bytes = b""
    ) -> None:
        first = begun or await reader.read(1)
        if first == b"P":  # POST: the prompt hook. The tool hook sends a length first.
            await self._answer_prompt_hook(reader, writer)
            return
        await super()._serve(reader, writer, first)

    async def _answer_prompt_hook(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            fields = (line.partition(":") for line in head.split("\r\n")[1:])
            headers = {name.lower(): value.strip() for name, _, value in fields}
            # Unread data would reset the connection under the answer.
            sent = await reader.readexactly(int(headers.get("content-length", "0")))
            login = headers.get("authorization", "")
            status, answer = "401 Unauthorized", b"{}"
            if secrets.compare_digest(login, f"Bearer {self._prompt_token}"):
                payload = json.loads(sent or b"{}")
                if "toolName" in payload:
                    answer = json.dumps(await self._finished(payload)).encode()
                else:
                    note_prompt_hook(self._owner)
                status = "200 OK"
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(answer)}\r\nConnection: close\r\n\r\n".encode()
                + answer
            )
            await writer.drain()
        except Exception:
            logger.exception("copilot policy gate: a request of the plugin failed")
        finally:
            writer.close()

    async def _finished(self, payload: dict[str, Any]) -> dict[str, str]:
        """Show policies a call that ended; the server judged the result of our own tool."""
        from omnigent.inner.copilot_own_tools import own_tool
        from omnigent.inner.copilot_tool_hook import result_answer

        turn = policy_turn(self._owner)
        if turn is None or (
            "agentId" not in payload and await own_tool(self._owner, payload["toolName"])
        ):
            return {}
        if turn != policy_turn(self._owner):
            return {}
        call = gate_call(self._owner, payload["toolName"], payload.get("toolArgs"))
        answer = await result_answer(tool_event_port(self._owner), payload, call)
        return answer if answer and turn == policy_turn(self._owner) else {}

    def environment(self) -> dict[str, str]:
        return {
            GATE_PORT_ENV: str(self.port),
            "OMNIGENT_ACP_GATE_TOKEN": self._token,
            "OMNIGENT_ACP_PYTHON": sys.executable,
        }

    async def decide(self, payload: object) -> dict[str, object] | None:
        """Decide one tool call; policy evaluation and the card must end before the CLI's hook."""
        waiting = asyncio.create_task(self._hold_the_turn())
        try:
            async with asyncio.timeout(GATE_REVIEW_SECONDS):
                return await self._decide(payload)
        except TimeoutError:
            return _deny("The approval was not answered in time")
        finally:
            waiting.cancel()

    async def _hold_the_turn(self) -> None:
        """Tell the turn that its agent works: it ends when it hears nothing for minutes."""
        while True:
            await asyncio.sleep(_STILL_WAITS_S)
            self._owner._queue.put_nowait({"method": "omnigent/waits"})  # type: ignore[attr-defined]

    async def _decide(self, payload: object) -> dict[str, object] | None:
        """Deny the call, or answer nothing: then Copilot's own rules and mode decide.

        Any other answer would skip the rules by which a person forbids Copilot a tool. So a
        person's yes is noted, and answers the permission request that may follow.
        """
        from omnigent.inner.copilot_own_tools import SUBMIT_PLAN_TOOL, own_tool
        from omnigent.inner.copilot_tool_hook import NEVER_ASKED, tool_arguments

        if not isinstance(payload, dict) or not payload.get("toolName"):
            return _deny(_FAILED)
        owner, call_id = self._owner, payload.get("toolCallId")
        turn = policy_turn(owner)
        if turn is None:
            return _deny(_FAILED)
        if getattr(owner, "_copilot_plan_proposal", None) is not None:
            return _deny("Plan submitted for review. End the turn without implementing it.")
        tool, arguments = payload["toolName"], payload.get("toolArgs")
        # A model server can repeat an id: what was noted of an earlier call is not for this one.
        forget_plan_submission(owner, call_id)
        note_accepted(owner, call_id, None)
        note_judged(owner, call_id)
        if await lost_hook(owner) or turn != policy_turn(owner):
            return _deny(_FAILED)
        try:
            # The server judges our own tool, and asks, before it runs; judged here too, one call
            # would count twice. A sub-agent's file can bring a server with our name.
            own = await own_tool(owner, tool) if "agentId" not in payload else None
            if turn != policy_turn(owner):
                return _deny(_FAILED)
            if own == SUBMIT_PLAN_TOOL and turn and isinstance(call_id, str) and call_id:
                call = PolicyToolCall(own, tool_arguments(arguments))
                _, refusal = await self._judge(tool, call, turn)
                if refusal is not None:
                    return _deny(refusal)
                if await lost_hook(owner) or turn != policy_turn(owner):
                    return _deny(_FAILED)
                note_plan_submission(owner, turn, call_id, call.arguments)
                return None
            ours = own is not None
            if ours:
                call = PolicyToolCall(tool, tool_arguments(arguments))
                note_judged(owner, call_id, tool, call)
            else:
                call = gate_call(owner, tool, arguments)
            if asks_person(owner):
                accepted, refusal = await ask_about(
                    owner, tool, arguments, judged_id=call_id if ours else None
                )
            elif ours:
                accepted, refusal = False, None
            else:
                accepted, refusal = await self._judge(tool, call, turn)
            if not accepted and refusal is None:
                accepted, refusal = await self._ask_about_own_tool(tool, arguments)
        except Exception:  # noqa: BLE001
            return _deny(_FAILED)
        # The card or hook check can finish after a new prompt has reused the call id.
        if (accepted and await lost_hook(owner)) or turn != policy_turn(owner):
            return _deny(_FAILED)
        if refusal is not None:
            note_judged(owner, call_id)
            return _deny(refusal)
        # Copilot's own request about the call, if one follows, is still a person's to answer.
        note_judged(owner, call_id, tool, call)
        # The plan and the question that these tools show are still the person's to answer.
        if accepted and tool not in NEVER_ASKED:
            note_accepted(owner, call_id, tool_arguments(arguments))
        return None

    async def _ask_about_own_tool(self, tool: str, raw: object) -> tuple[bool, str | None]:
        """Ask a person about a call of our tool where the session's mode needs it.

        By the name alone: of a sub-agent's call nobody knows whether the server is ours.
        """
        from omnigent.inner.copilot_own_tools import named_own_tool
        from omnigent.inner.copilot_tool_hook import tool_arguments

        own, arguments = named_own_tool(self._owner, tool), tool_arguments(raw)
        declined = self._question(own, arguments) if self._question and own else None
        if declined is None:
            return False, None
        reviewer = getattr(self._owner, "_elicitation_handler", None)
        accepted = await _review(reviewer, tool, arguments)
        return accepted, None if accepted else declined

    async def _judge(self, tool: str, call: PolicyToolCall, turn: int) -> tuple[bool, str | None]:
        """Return whether a person accepted the call, and why it is refused, if it is."""
        evaluator = getattr(self._owner, "_policy_evaluator", None)
        if evaluator is None:
            return False, _FAILED
        card = PolicyCard(evaluator)
        verdict = await card("PHASE_TOOL_CALL", {"name": call.name, "arguments": call.arguments})
        action = getattr(verdict, "action", None)
        accepted = card.accepted
        if action == "POLICY_ACTION_ASK" and turn == policy_turn(self._owner):
            # A person decides when one is attached; with no reviewer the ask is denied.
            reviewer = getattr(self._owner, "_elicitation_handler", None)
            accepted = await _review(reviewer, tool, call.arguments)
        if accepted or action in ("POLICY_ACTION_ALLOW", "POLICY_ACTION_UNSPECIFIED"):
            return accepted, None
        return False, getattr(verdict, "reason", "") or "Denied by Omnigent policy"


def _deny(reason: str) -> dict[str, object]:
    return {"permissionDecision": "deny", "permissionDecisionReason": reason}


async def _review(reviewer: Any, name: str, arguments: dict) -> bool:
    """Whether the card was approved; no reviewer or an error is a refusal."""
    if reviewer is None:
        return False
    try:
        return bool(await reviewer(name, arguments))
    except Exception:  # noqa: BLE001 - a card that cannot be shown approves nothing
        return False


async def start_behind_gate(
    executor: Any,
    start: Callable[[Any], Awaitable[None]],
    question: OwnToolQuestion | None = None,
) -> None:
    """Start the agent with a new gate, which closes again when the start fails."""
    if gate := getattr(executor, "_copilot_gate", None):
        gate.close()
    executor._copilot_gate = AssistedGate(executor, question)
    await executor._copilot_gate.start()
    try:
        await start(executor)
    except BaseException:
        executor._copilot_gate.close()
        raise


def wrap_close(original: Callable) -> Callable:
    @functools.wraps(original)
    async def close(self: Any) -> None:
        try:
            await original(self)
        finally:
            drop_plugin(self)
            if gate := getattr(self, "_copilot_gate", None):
                gate.close()

    return close


def reject_once(executor: AcpExecutor | type[AcpExecutor], params: dict) -> dict:
    options = [
        o
        for o in params.get("options") or []
        if isinstance(o, dict) and o.get("kind") == "reject_once" and o.get("optionId")
    ]
    return executor._permission_outcome({"options": options}, allow=False)
