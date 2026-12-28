"""The policy gate of a Copilot CLI (ACP) session.

The CLI's prompt hook tells it over HTTP that the hooks of the session's plugin run. In a
session that :mod:`omnigent.inner.copilot_cli_modes` gates, the CLI's tool hook also sends it
every tool call before Copilot's own review.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import secrets
import sys
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from omnigent.inner.acp_copilot_policy_hook import (
    GATE_PORT_ENV,
    GATE_REVIEW_SECONDS,
    drop_plugin,
    lost_hook,
    note_prompt_hook,
)
from omnigent.inner.codex_sdk_policy_hook import CodexPolicyGate
from omnigent.runtime.tool_events import PolicyCard

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpExecutor

logger = logging.getLogger(__name__)


class AssistedGate(CodexPolicyGate):
    """Reuse the authenticated loopback transport, not Codex's hook dialect."""

    def __init__(self, owner: object) -> None:
        super().__init__(owner)
        # Its own: the plugin's file names it, and it must open nothing else.
        self._prompt_token = secrets.token_urlsafe(32)

    def prompt_hook(self, timeout_s: int) -> dict[str, object]:
        """The plugin's prompt hook: a request to this gate, so no program starts for it."""
        return {
            "type": "http",
            "url": f"http://127.0.0.1:{self.port}/prompt",
            "headers": {"Authorization": f"Bearer {self._prompt_token}"},
            "timeoutSec": timeout_s,
        }

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        first = await reader.read(1)
        if first == b"P":  # POST: the prompt hook. The tool hook sends JSON.
            await self._answer_prompt_hook(reader, writer)
            return
        request = asyncio.StreamReader()
        request.feed_data(first + await reader.read())
        request.feed_eof()
        await super()._serve(request, writer)

    async def _answer_prompt_hook(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            fields = (line.partition(":") for line in head.split("\r\n")[1:])
            headers = {name.lower(): value.strip() for name, _, value in fields}
            # Unread data would reset the connection under the answer.
            await reader.readexactly(int(headers.get("content-length", "0")))
            login = headers.get("authorization", "")
            status = "401 Unauthorized"
            if secrets.compare_digest(login, f"Bearer {self._prompt_token}"):
                note_prompt_hook(self._owner)
                status = "200 OK"
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
                "Content-Length: 2\r\nConnection: close\r\n\r\n{}".encode()
            )
            await writer.drain()
        except Exception:
            logger.exception("copilot policy gate: the prompt hook's request failed")
        finally:
            writer.close()

    def environment(self) -> dict[str, str]:
        return {
            GATE_PORT_ENV: str(self.port),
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
        from omnigent.inner.copilot_own_tools import own_tool
        from omnigent.inner.copilot_tool_hook import NEVER_ASKED, hook_policy_input

        denied: dict[str, object] = {
            "permissionDecision": "deny",
            "permissionDecisionReason": "GitHub Copilot policy check failed",
        }
        if not isinstance(payload, dict) or not payload.get("toolName"):
            return denied
        if await lost_hook(self._owner):
            return denied
        tool = payload["toolName"]
        # The server judges our own tool, and asks, before it runs; judged here too, one call
        # would count twice. A sub-agent's file can bring a server with our name.
        if "agentId" not in payload and await own_tool(self._owner, tool):
            return None
        name, arguments = hook_policy_input(tool, payload.get("toolArgs"))
        try:
            evaluator = getattr(self._owner, "_policy_evaluator", None)
            if evaluator is None:
                return denied
            card = PolicyCard(evaluator)
            verdict = await card("PHASE_TOOL_CALL", {"name": name, "arguments": arguments})
        except Exception:  # noqa: BLE001
            return denied
        action = getattr(verdict, "action", None)
        accepted = card.accepted
        if action == "POLICY_ACTION_ASK":
            # A person decides when one is attached; with no reviewer the ask is denied.
            reviewer = getattr(self._owner, "_elicitation_handler", None)
            accepted = await _review(reviewer, name, arguments)
        if accepted:
            # No permission request follows an allow, so the hook is looked at again here.
            if await lost_hook(self._owner):
                return denied
            # The yes was to this call, so Copilot need not ask about it too. The plan and the
            # question that these tools show are still the person's to answer.
            return None if tool in NEVER_ASKED else {"permissionDecision": "allow"}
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


async def start_behind_gate(executor: Any, start: Callable[[Any], Awaitable[None]]) -> None:
    """Start the agent with a new gate, which closes again when the start fails."""
    if gate := getattr(executor, "_copilot_gate", None):
        gate.close()
    executor._copilot_gate = AssistedGate(executor)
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


async def reject_residual(executor: AcpExecutor, request: dict) -> None:
    """Answer a request the CLI's judge deferred to a human; never turn it into an approval."""
    result = reject_once(executor, request.get("params") or {})
    await executor._send({"jsonrpc": "2.0", "id": request["id"], "result": result})
