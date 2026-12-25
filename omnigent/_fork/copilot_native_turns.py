"""What rides along with a web message to native Copilot: a changed model, a fork's history.

Copilot switches with ``/model <id>`` and writes the change to its recording; during a turn it
does so when the turn ends, and for an id it does not know it writes nothing. A fork starts an
empty Copilot session, so its earlier turns go as text in front of the first message, framed as
native Cursor does it; the mirror takes them out again.
"""

from __future__ import annotations

import copy
import functools
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_native_launch import HARNESS, replace_capabilities
from omnigent._fork.copilot_native_pane import _turn_open
from omnigent._fork.copilot_native_state import _read_bytes, _records
from omnigent._fork.patches import Patch, register
from omnigent.harness_capabilities import ForkHistory

if TYPE_CHECKING:
    import httpx

_logger = logging.getLogger(__name__)

# The runner writes it at each launch; the executor, in another process, reads it.
_LAUNCH_FILE = "copilot_launch.json"
_CONFIRM_S = 10.0
# How long a message waits for the open turn to end, so that the switch can happen.
_HOLD_S = 8 * 60.0
_POLL_S = 0.2
# Copilot replaces a text of about 20 KB with a file reference the model may not open.
_MAX_MESSAGE_BYTES = 18_000
_MIN_HISTORY_BYTES = 1_000
_LEFT_OUT = "[The earlier part of the conversation is left out.]\n\n"

replace_capabilities(fork_history=ForkHistory.PREAMBLE)


def _write_launch(bridge_dir: Path, model: str, events_file: str) -> None:
    """Record the web's model pick that Copilot has been told about, and its recording."""
    content = json.dumps({"model": model, "events_file": events_file})
    (bridge_dir / _LAUNCH_FILE).write_text(content, encoding="utf-8")


def _read_launch(bridge_dir: Path) -> dict[str, str] | None:
    try:
        return json.loads((bridge_dir / _LAUNCH_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def _model_changes(events_file: Path, start: int = 0) -> list[dict[str, Any]]:
    """Return the model changes recorded behind *start*; none while there is no recording."""
    try:
        data = _read_bytes(events_file, start)
    except FileNotFoundError:
        return []
    return [
        record["data"]
        for _, record in _records(data)
        if record.get("type") == "session.model_change"
    ]


async def _switch_model(
    module: Any, bridge_dir: Path, events_file: Path, model: str
) -> str | None:
    """Switch Copilot to *model*; return why the message must not follow, if it must not."""
    import asyncio

    refusal = None
    changes = await asyncio.to_thread(_model_changes, events_file)
    name = changes[-1].get("newModel") if changes else None
    provider = changes[-1].get("providerId") if changes else None
    # The person can have made the same change in the terminal already.
    if model not in (name, f"{provider}/{name}"):
        start = events_file.stat().st_size if events_file.exists() else 0
        try:
            await asyncio.to_thread(
                module.inject_user_message, bridge_dir, content=f"/model {model}"
            )
        except RuntimeError as exc:
            return module.describe_exception(exc)
        if not await _confirmed(events_file, start, bridge_dir):
            refusal = (
                f"Copilot did not confirm the change to {model}, so your message was not sent. "
                "Send it again to go on with the model Copilot is using."
            )
    # Also after a refusal: the pick is not tried again, so the next message goes through.
    _write_launch(bridge_dir, model, str(events_file))
    return refusal


async def _confirmed(events_file: Path, start: int, bridge_dir: Path) -> bool:
    """Wait until Copilot records a ``/model`` behind *start*; an open turn delays it."""
    import asyncio

    from omnigent.harnesses.copilot_native import bridge

    limit = time.monotonic() + _HOLD_S
    deadline = time.monotonic() + _CONFIRM_S
    while time.monotonic() < deadline:
        changes = await asyncio.to_thread(_model_changes, events_file, start)
        if any(change.get("source") == "model_command" for change in changes):
            return True
        pane = await asyncio.to_thread(bridge.capture_copilot_pane, bridge_dir)
        if _turn_open(pane or "", bridge):
            deadline = min(limit, time.monotonic() + _CONFIRM_S)
        await asyncio.sleep(_POLL_S)
    return False


def _with_history(history: str, text: str) -> str | None:
    """Put *history* in front of *text*, its newest part if it is long; ``None`` without room."""
    from omnigent.harnesses.cursor_native.bridge import wrap_fork_preamble

    encoded = history.encode()
    room = _MAX_MESSAGE_BYTES - len(wrap_fork_preamble("", text).encode())
    if len(encoded) > room:
        keep = room - len(_LEFT_OUT.encode())
        if keep < _MIN_HISTORY_BYTES:
            return None
        history = _LEFT_OUT + encoded[-keep:].decode(errors="ignore")
    return wrap_fork_preamble(history, text)


def _run_turn(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Switch the model first, and put a fork's history in front of its first message."""
    import asyncio

    from omnigent.harnesses.cursor_native.bridge import clear_fork_preamble, read_fork_preamble

    @functools.wraps(original)
    async def run_turn(
        self: Any, messages: list[Any], tools: list[Any], system_prompt: str, config: Any = None
    ) -> AsyncIterator[Any]:
        bridge_dir = self._bridge_dir
        launch = _read_launch(bridge_dir)
        model = config.model if config is not None and launch is not None else None
        if launch is not None and model == launch["model"]:
            # Sending it again would undo a change made in the terminal since.
            model = None
        history = read_fork_preamble(bridge_dir)
        if not model and not history:
            async for event in original(self, messages, tools, system_prompt, config):
                yield event
            return

        await self._ensure_ready()
        # One lock around it all, or a message sent meanwhile overtakes this one. Upstream's
        # turn takes the lock itself, so it runs on a copy that has its own.
        async with self._inject_lock:
            failure = None
            if launch is not None and model:
                failure = await _switch_model(
                    module, bridge_dir, Path(launch["events_file"]), model
                )
            if failure is not None:
                events = [
                    module.ExecutorError(message=failure, preserve_session=True, undelivered=True)
                ]
            else:
                text = module._latest_user_text(messages, bridge_dir) if history else ""
                framed = _with_history(history, text) if history and text else None
                if framed is not None:
                    messages = [{"role": "user", "content": framed}]
                turn = copy.copy(self)
                turn._inject_lock = asyncio.Lock()
                events = [
                    event async for event in original(turn, messages, tools, system_prompt, config)
                ]
                if framed is not None and isinstance(events[-1], module.TurnComplete):
                    clear_fork_preamble(bridge_dir)
        for event in events:
            yield event

    return run_turn


def _launch_config(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Leave the executor what this launch starts with, and a fork's history until it is told."""

    @functools.wraps(original)
    async def launch_config(
        *, session_id: str, server_client: httpx.AsyncClient | None, harness: str = "pi-native"
    ) -> Any:
        config = await original(
            session_id=session_id, server_client=server_client, harness=harness
        )
        if harness != HARNESS:
            return config
        from omnigent.harnesses.claude_native.main import (
            _fetch_all_session_items_for_claude_resume,
        )
        from omnigent.harnesses.copilot_native import bridge
        from omnigent.harnesses.cursor_native.bridge import write_fork_preamble

        bridge_dir = bridge.bridge_dir_for_session_id(session_id)
        events_file = bridge.copilot_events_file(
            config.external_session_id or bridge.copilot_session_id_for_conversation(session_id)
        )
        _write_launch(bridge_dir, config.model_override or "", str(events_file))
        # Copilot starts a recording with the first message, so with one the history was sent.
        if config.fork_carry_history and server_client is not None and not events_file.exists():
            try:
                items = await _fetch_all_session_items_for_claude_resume(server_client, session_id)
                write_fork_preamble(bridge_dir, module._cursor_fork_history_preamble(items))
            except Exception:  # the fork still starts, as native Cursor's does
                _logger.warning(
                    "copilot-native: could not read the history of fork %s",
                    session_id,
                    exc_info=True,
                )
        return config

    return launch_config


def _event_to_item(original: Callable[..., Any], module: Any) -> Callable[..., Any]:  # noqa: ARG001
    """Mirror only what the person wrote, without the history in front of it."""
    from omnigent.harnesses.cursor_native.bridge import FORK_HISTORY_OPEN_TAG
    from omnigent.harnesses.cursor_native.forwarder import _FORK_HISTORY_RE

    @functools.wraps(original)
    def event_to_item(event: dict[str, Any], agent_name: str) -> Any:
        data = event.get("data")
        content = data.get("content") if isinstance(data, dict) else None
        if (
            event.get("type") == "user.message"
            and isinstance(data, dict)
            and isinstance(content, str)
            and content.startswith(FORK_HISTORY_OPEN_TAG)
        ):
            written = _FORK_HISTORY_RE.sub("", content, count=1)
            event = {**event, "data": {**data, "content": written}}
        return original(event, agent_name)

    return event_to_item


def _post_usage(
    original: Callable[..., Awaitable[None]],
    module: Any,
) -> Callable[..., Awaitable[None]]:
    """Show the model that answered, also after a change in the terminal or a refused one."""
    import httpx

    from omnigent.harnesses.copilot_native import bridge
    from omnigent.util.http_retry import wait_out_rate_limits

    shown: dict[str, str] = {}

    @functools.wraps(original)
    async def post(client: httpx.AsyncClient, *, session_id: str, state: Any, usage: Any) -> None:
        await original(client, session_id=session_id, state=state, usage=usage)
        launched = (bridge.bridge_dir_for_session_id(session_id) / _LAUNCH_FILE).exists()
        if not launched or not usage.model or shown.get(session_id) == usage.model:
            return
        try:
            response = await wait_out_rate_limits(
                lambda: client.post(
                    f"/v1/sessions/{session_id}/events",
                    json={"type": "external_model_change", "data": {"model": usage.model}},
                ),
                budget_s=module._POST_TIMEOUT_S,
            )
            response.raise_for_status()
        except httpx.HTTPError:
            # Raising would hold the whole mirror back; the next answer reports it again.
            _logger.warning("copilot-native: could not show the model of %s", session_id)
        else:
            shown[session_id] = usage.model

    return post


def _message_event(original: Callable[..., Any], module: Any) -> Callable[..., Any]:  # noqa: ARG001
    """Send the web's model pick with each message; upstream sends only a routed model."""

    @functools.wraps(original)
    def build(conv: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        event = original(conv, *args, **kwargs)
        if event["harness"] == HARNESS and conv.model_override:
            event.setdefault("model_override", conv.model_override)
        return event

    return build


register(
    Patch(
        "omnigent.inner.copilot_native_executor",
        "CopilotNativeExecutor.run_turn",
        _run_turn,
        "0b6bcdb7971aa95c",
        "switch the model and carry a fork's history with the next message",
    )
)
register(
    Patch(
        "omnigent.runner.native.orchestration",
        "_pi_native_launch_config",
        _launch_config,
        "5d9f1d4a2adef646",
        "leave the executor the launched model and a fork's history",
    )
)
register(
    Patch(
        "omnigent.harnesses.copilot_native.forwarder",
        "_event_to_item",
        _event_to_item,
        "6cf7d43ec2516b3b",
        "mirror a fork's first message without the history in front of it",
    )
)
register(
    Patch(
        "omnigent.harnesses.copilot_native.forwarder",
        "_post_external_session_usage",
        _post_usage,
        "81c87db4efdc14b9",
        "show the model that answered",
    )
)
register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_build_native_terminal_message_event",
        _message_event,
        "890c253b169fc513",
        "a model picked in the web reaches native Copilot with the next message",
    )
)
