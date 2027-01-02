"""What rides along with a web message to native Copilot: a changed model, a fork's history.

Copilot switches with ``/model <id>`` and records the change; during a turn it does so when the
turn ends, and for an id it does not know it records nothing. Before the first message of a
launch it records nothing at all. A fork starts an empty Copilot session, so its earlier turns
go as text in front of the first message, framed as native Cursor does it; the mirror takes
them out again.
"""

from __future__ import annotations

import copy
import functools
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_import import claim_recording
from omnigent._fork.copilot_native_attachments import with_earlier_files
from omnigent._fork.copilot_native_launch import (
    HARNESS,
    _not_supported,
    current_launch,
    replace_capabilities,
)
from omnigent._fork.copilot_native_pane import _last_stop, _stop_before_wait, _stoppable
from omnigent._fork.copilot_native_state import _read_bytes, _records
from omnigent._fork.patches import Patch, register
from omnigent.gateway_models import copilot_model_for
from omnigent.harness_capabilities import ForkHistory
from omnigent.windows_file_locks import (
    wrap_retry_on_sharing_violation,
    write_json_with_retry,
)

if TYPE_CHECKING:
    import httpx

_logger = logging.getLogger(__name__)

# The runner writes it at each launch; the executor, in another process, reads it.
_LAUNCH_FILE = "copilot_launch.json"
_CONFIRM_S = 10.0
# How long a message waits for the open turn to end, so that the switch can happen.
_HOLD_S = 8 * 60.0
_POLL_S = 1.0
_NOT_APPLIED = "model_change_not_applied"
# Copilot replaces a text of about 20 KB with a file reference the model may not open.
_MAX_MESSAGE_BYTES = 18_000
_MIN_HISTORY_BYTES = 1_000
_LEFT_OUT = "[The earlier part of the conversation is left out.]\n\n"
# Where a message starts in the text of ``_cursor_fork_history_preamble``.
_NEXT_MESSAGE = re.compile(r"\n\n(?=(?:You|Assistant): )")

replace_capabilities(fork_history=ForkHistory.PREAMBLE)


@dataclass(frozen=True)
class _Launch:
    """What Copilot was told about its model since it was launched.

    :param pick: The web's pick that was last acted on; ``""`` for none.
    :param model: The model it started with; ``""`` when Copilot or a launch argument chose it.
    :param events_file: Its recording, which an earlier launch can have begun.
    :param start: The size of the recording at the launch.
    :param unconfirmed: The size of the recording when Copilot had not confirmed *pick*.
    :param offered: The connection's models; ``None`` without a connection.
    """

    pick: str
    model: str
    events_file: str
    start: int
    unconfirmed: int | None = None
    offered: list[dict[str, Any]] | None = None


def _write_launch(bridge_dir: Path, launch: _Launch) -> None:
    write_json_with_retry(bridge_dir / _LAUNCH_FILE, asdict(launch))


def _read_launch(bridge_dir: Path) -> _Launch | None:
    read_text = wrap_retry_on_sharing_violation((bridge_dir / _LAUNCH_FILE).read_text)
    try:
        return _Launch(**json.loads(read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None


def _size(events_file: str) -> int:
    try:
        return Path(events_file).stat().st_size
    except FileNotFoundError:
        return 0


def watch_prompt_receipt(bridge_dir: Path, content: str) -> Callable[[], bool]:
    """Watch for this prompt in complete records appended after promotion begins."""
    launch = _read_launch(bridge_dir)
    if launch is None:
        return lambda: False
    path = Path(launch.events_file)
    offset = _size(launch.events_file)
    expected = content.strip()

    def recorded() -> bool:
        nonlocal offset
        try:
            records = _records(_read_bytes(path, offset), offset)
        except OSError:
            return False
        if records:
            offset = records[-1][0]
        for _, record in records:
            if record.get("type") == "user.message":
                data = record["data"]
                text = data.get("content")
                if (
                    not data.get("source")
                    and isinstance(text, str)
                    and text.replace("\r\n", "\n").replace("\r", "\n").strip() == expected
                ):
                    return True
        return False

    return recorded


def _model_changes(launch: _Launch, start: int, *, startup: bool = False) -> list[dict[str, Any]]:
    """Return the model changes recorded behind *start*, or those that starting Copilot made."""
    try:
        data = _read_bytes(Path(launch.events_file), start)
    except FileNotFoundError:
        return []
    changes = [
        record["data"]
        for _, record in _records(data)
        if record.get("type") == "session.model_change"
    ]
    return [
        change
        for change in changes
        if startup
        == (change.get("source") == "startup" or change.get("cause") == "initial_resolution")
    ]


def _current(launch: _Launch) -> dict[str, Any]:
    """Return the change to the current model; its ``newModel`` is ``""`` while it is unknown."""
    changes = _model_changes(launch, launch.start)
    if not changes and not launch.model:
        changes = _model_changes(launch, launch.start, startup=True)
    return changes[-1] if changes else {"newModel": launch.model}


def _changes_to(change: dict[str, Any], model: str) -> bool:
    return model in (change["newModel"], f"{change.get('providerId')}/{change['newModel']}")


def _offered_id(launch: _Launch, model: str) -> str:
    """Return the connection's name for *model*, which can be an alias, as the launch does."""
    return copilot_model_for(launch.offered or [], model) or model


async def _switch_model(module: Any, bridge_dir: Path, model: str, stop_before: str) -> str | None:
    """Switch Copilot to *model*; return why the message must not follow, if it must not."""
    import asyncio

    from omnigent.harnesses.copilot_native import bridge

    launch = _read_launch(bridge_dir)
    if launch is None:
        return None
    model = _offered_id(launch, model)
    if _changes_to(await asyncio.to_thread(_current, launch), model):
        settled = replace(launch, pick=model, unconfirmed=None)
        if settled != launch:
            _write_launch(bridge_dir, settled)
        return None
    if model == launch.pick and (
        launch.unconfirmed is None
        or await asyncio.to_thread(_model_changes, launch, launch.unconfirmed)
    ):
        # Changed in Copilot after the pick. That model stays, and the mirror says so.
        return None

    sent_at = _size(launch.events_file)
    if launch.offered is not None:
        # The CLI has no ``/model`` while it runs on a provider of ours.
        _write_launch(bridge_dir, replace(launch, pick=model, unconfirmed=sent_at))
        return (
            "On a project connection GitHub Copilot changes its model only at a start, so your "
            f"message was not sent. Restart the session to use {model}, or pick the previous "
            "model again."
        )
    # A turn that has just begun can have no records yet.
    pane = await asyncio.to_thread(bridge.capture_copilot_pane, bridge_dir)
    working = _stoppable(pane or "", bridge)
    try:
        await asyncio.to_thread(
            module.inject_user_message, bridge_dir, content=f"/model {model}", opens_turn=False
        )
    except RuntimeError as exc:
        return module.describe_exception(exc)
    if sent_at <= launch.start and not working:
        # The first message brings the first records, so it cannot wait for one. If they show
        # another model, the mirror says so and the next message tries again.
        confirmed, unconfirmed = True, launch.start
    else:
        confirmed = await _confirmed(launch, model, sent_at, bridge_dir, stop_before)
        unconfirmed = None if confirmed else _size(launch.events_file)
    # A restart during the wait has left its own.
    if _read_launch(bridge_dir) == launch:
        _write_launch(bridge_dir, replace(launch, pick=model, unconfirmed=unconfirmed))
    if _last_stop(bridge_dir) != stop_before:
        return (
            f"You stopped GitHub Copilot while your message waited for the change to {model}, so "
            "it was not sent. Send it again if you still want it."
        )
    if confirmed:
        return None
    return (
        f"GitHub Copilot did not confirm the change to {model}, so your message was not sent. "
        "Send it again to try once more, or pick another model."
    )


async def _confirmed(
    launch: _Launch, model: str, sent_at: int, bridge_dir: Path, stop_before: str
) -> bool:
    """Wait until Copilot records *model* behind *sent_at*; a turn or its question delays it."""
    import asyncio

    from omnigent.harnesses.copilot_native import bridge

    limit = time.monotonic() + _HOLD_S
    deadline = time.monotonic() + _CONFIRM_S
    while time.monotonic() < deadline and _last_stop(bridge_dir) == stop_before:
        changes = await asyncio.to_thread(_model_changes, launch, sent_at)
        if any(_changes_to(change, model) for change in changes):
            return True
        pane = await asyncio.to_thread(bridge.capture_copilot_pane, bridge_dir)
        if _stoppable(pane or "", bridge):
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
        history = encoded[-keep:].decode(errors="ignore")
        # A last message that is too long by itself has no border to cut at.
        if border := _NEXT_MESSAGE.search(history):
            history = history[border.end() :]
        history = _LEFT_OUT + history
    return wrap_fork_preamble(history, text)


def _run_turn(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Switch the model first, and put a fork's history in front of its first message."""
    import asyncio

    from omnigent.harnesses.cursor_native.bridge import clear_fork_preamble, read_fork_preamble
    from omnigent.inner.executor import InjectionDeliveryAmbiguous

    async def deliver(
        self: Any, messages: list[Any], tools: list[Any], system_prompt: str, config: Any = None
    ) -> AsyncIterator[Any]:
        bridge_dir = self._bridge_dir
        model = config.model if config is not None else None
        history = read_fork_preamble(bridge_dir)
        if not model and not history:
            async for event in original(self, messages, tools, system_prompt, config):
                yield event
            return

        stop_before = _last_stop(bridge_dir)
        try:
            await self._ensure_ready()
        except RuntimeError as exc:
            yield module.ExecutorError(message=str(exc), preserve_session=True, undelivered=True)
            return
        # One lock around it all, or a message sent meanwhile overtakes this one. Upstream's
        # turn takes the lock itself, so it runs on a copy that has its own.
        async with self._inject_lock:
            failure = None
            if model:
                failure = await _switch_model(module, bridge_dir, model, stop_before)
            if failure is not None:
                events = [
                    module.ExecutorError(
                        message=failure,
                        preserve_session=True,
                        code=_NOT_APPLIED,
                        undelivered=True,
                    )
                ]
            else:
                text = module._latest_user_text(messages, bridge_dir) if history else ""
                framed = _with_history(history, text) if history and text else None
                if framed is not None:
                    messages = [{"role": "user", "content": framed}]
                turn = copy.copy(self)
                turn._inject_lock = asyncio.Lock()
                # Waiting for the composer again would forget a Stop made since.
                turn._ready = True
                _stop_before_wait[bridge_dir] = stop_before
                events = [
                    event async for event in original(turn, messages, tools, system_prompt, config)
                ]
                if framed is not None and isinstance(events[-1], module.TurnComplete):
                    clear_fork_preamble(bridge_dir)
        for event in events:
            yield event

    @functools.wraps(original)
    async def run_turn(self: Any, *args: Any, **options: Any) -> AsyncIterator[Any]:
        try:
            async for event in deliver(self, *args, **options):
                yield event
        except InjectionDeliveryAmbiguous as error:
            yield module.ExecutorError(message=str(error))
        finally:
            # Left by a message that was not typed, it would make an old Stop end the next one.
            _stop_before_wait.pop(self._bridge_dir, None)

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
        from omnigent.config import load_effective_config
        from omnigent.harness_startup_config import resolve_harness_args
        from omnigent.harnesses.claude_native.main import (
            _fetch_all_session_items_for_claude_resume,
        )
        from omnigent.harnesses.copilot_native import bridge
        from omnigent.harnesses.copilot_native.main import copilot_model_effort_args
        from omnigent.harnesses.cursor_native.bridge import write_fork_preamble

        launching = current_launch.get(None)
        # The steps before this one checked the arguments that the session had then.
        if launching is not None and config.terminal_launch_args != module._factory_launch_args(
            launching.session, harness
        ):
            raise _not_supported(
                "GitHub Copilot was not started, because the session's arguments changed "
                "meanwhile. Start the session again."
            )
        # The host's own arguments come first, as for Claude Code, so the session's win.
        args = resolve_harness_args(
            HARNESS,
            tuple(config.terminal_launch_args or ()),
            cfg=load_effective_config(workspace=config.workspace),
        )
        config = replace(config, terminal_launch_args=args or None)
        claimed = claim_recording(session_id, config.external_session_id, config.fork_source_id)
        own_id = (
            config.external_session_id
            if claimed
            else bridge.copilot_session_id_for_conversation(session_id)
        )
        if config.external_session_id not in (None, own_id):
            raise _not_supported(
                "GitHub Copilot was not started, because this session names a Copilot "
                "conversation that is not its own. Start a new session."
            )
        bridge_dir = bridge.bridge_dir_for_session_id(session_id)
        events_file = bridge.copilot_events_file(own_id)
        pick = config.model_override or ""
        # Empty when a launch argument names another model.
        from_pick = copilot_model_effort_args(args, model=pick, reasoning_effort=None)
        route = launching.route if launching is not None else None
        launched, offered = pick if from_pick else "", None
        if route is not None:
            from omnigent._fork.copilot_routes import (
                native_launch_model,
                offered_models,
                route_model,
            )

            launched = native_launch_model(route, [*args, *from_pick])[1] or ""
            offered = offered_models(route)
            pick = (route_model(route, pick) or pick) if pick else ""
        _write_launch(
            bridge_dir,
            _Launch(
                pick=pick,
                model=launched,
                events_file=str(events_file),
                start=_size(str(events_file)),
                offered=offered,
            ),
        )
        # Copilot starts a recording with the first message, so with one the history was sent.
        # An imported or continued chat has none on another computer than its own.
        carries_history = config.fork_carry_history or claimed
        if carries_history and server_client is not None and not events_file.exists():
            try:
                items = await _fetch_all_session_items_for_claude_resume(server_client, session_id)
                items = await with_earlier_files(
                    server_client, session_id=session_id, items=items, bridge_dir=bridge_dir
                )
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


def _other_model_notice(module: Any, uuid: str, current: str, launch: _Launch) -> Any:
    """Say in the chat that Copilot uses *current* although another model is chosen in the web."""
    pick = launch.pick
    on_connection = launch.offered is not None
    remedy = "restart the session" if on_connection else f"enter /model {pick} in the terminal"
    return module._MirrorItem(
        uuid=uuid,
        item_type="error",
        item_data={
            "source": "execution",
            "code": _NOT_APPLIED,
            "level": "info",
            "message": (
                f"GitHub Copilot is using {current}, not {pick}, which is chosen in the web: "
                f"either its model was set in the terminal, or it did not accept {pick}. To use "
                f"{pick}, {remedy}."
            ),
        },
        response_id=f"copilot:{uuid}",
    )


def _post_usage(
    original: Callable[..., Awaitable[None]],
    module: Any,
) -> Callable[..., Awaitable[None]]:
    """Show the model that answered, and say so when it is not the one the web chose.

    Also posts the session's cost, which Copilot records apart from the tokens.
    """
    import asyncio

    import httpx

    from omnigent._fork.held_posts import HeldClient
    from omnigent.harnesses.copilot_native import bridge

    shown: dict[str, tuple[_Launch, str]] = {}

    @functools.wraps(original)
    async def post(client: httpx.AsyncClient, *, session_id: str, state: Any, usage: Any) -> None:
        async def send(kind: str, data: dict[str, Any]) -> None:
            response = await HeldClient(client).post(
                f"/v1/sessions/{session_id}/events", json={"type": kind, "data": data}
            )
            response.raise_for_status()

        cost = getattr(usage, "cost_usd", None)
        if cost is not None:
            # A total of the whole session, which says nothing about its tokens.
            data = {"cumulative_cost_usd": cost, "cost_covers_subagents": True}
            await send("external_session_usage", data)
            return
        await original(client, session_id=session_id, state=state, usage=usage)
        launch = _read_launch(bridge.bridge_dir_for_session_id(session_id))
        if launch is None or not usage.model or shown.get(session_id) == (launch, usage.model):
            return
        current = await asyncio.to_thread(_current, launch)
        try:
            await send("external_model_change", {"model": usage.model})
            # An answer can be mirrored after the switch that followed it.
            answered = current["newModel"].endswith(usage.model)
            if launch.pick and answered and not _changes_to(current, launch.pick):
                notice = _other_model_notice(module, usage.uuid, current["newModel"], launch)
                await module._post_conversation_item(client, session_id=session_id, item=notice)
        except httpx.HTTPError:
            # Raising would hold the whole mirror back; the next answer reports it again.
            _logger.warning("copilot-native: could not show the model of %s", session_id)
        else:
            shown[session_id] = (launch, usage.model)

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


def _answered_model_only(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Leave the web the pick until a Copilot terminal answers: it never launched spec.model."""
    from omnigent.harness_aliases import canonicalize_harness

    # The web shows llm_model over the pick, so here it must only ever be a reported one.
    @functools.wraps(original)
    def model_and_window(conv: Any, spec: Any) -> tuple[str | None, int | None]:
        model, window = original(conv, spec)
        harness = (conv.harness_override or module._spec_harness(spec)) if model else None
        if harness and canonicalize_harness(harness) == HARNESS:
            return None, window
        return model, window

    return model_and_window


register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_session_model_and_context_window",
        _answered_model_only,
        "9321e39d214208ad",
        "show a Copilot terminal's pick until an answer reports its model",
    )
)
register(
    Patch(
        "omnigent.inner.copilot_native_executor",
        "CopilotNativeExecutor.run_turn",
        _run_turn,
        "b2581bba92bc0711",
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
        "1ab381ca06a27703",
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
