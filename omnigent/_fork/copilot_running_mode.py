"""The permission mode of a running GitHub Copilot chat: changed on the page, seen in the terminal.

Each form of Copilot starts in the mode that the session's labels hold and confirms it. So a new
mode is stored, and the idle client or terminal ends: the next message starts Copilot again in the
new mode, with the chat it had.

A person can also change the mode in the terminal. That gives no right: the mode chosen on the page
stays the limit for the running terminal, and its next start. So the page shows a stricter mode,
and for a looser one the chosen mode, which is still the one that runs. A plan that was left stays
left: the next start goes on in agent mode, with the permission mode that was chosen. Going back to
Plan in the terminal is kept as well, because that is stricter.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import secrets
from collections.abc import Awaitable, Callable, Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_modes import (
    EXECUTION,
    EXECUTION_MODES,
    LABEL,
    MODE,
    PERMISSION_MODES,
    PLAN_AGAIN,
    PLAN_LEFT,
)
from omnigent._fork.copilot_native_modes import _RECORDED_PERMISSION, _SHOWN_PERMISSION, Modes
from omnigent._fork.copilot_started_modes import MODES
from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from fastapi.responses import Response

    from omnigent.entities import Conversation
    from omnigent.stores.conversation_store import ConversationStore

_logger = logging.getLogger(__name__)

# A goal's mode: Autopilot with the permission mode the chat has.
AUTOPILOT = "autopilot"
# What a running chat can change to. Allow all is chosen when a chat starts, as Claude Code's
# bypass is.
RUNNING_MODES = (*(mode for mode in MODES if mode != "allow-all"), AUTOPILOT)
# What Copilot's terminal reported last, for the page only. The mode "plan" hides its permission.
SEEN_MODE = "omnigent.copilot_terminal_mode"
SEEN_PERMISSION = "omnigent.copilot_terminal_permission"
SEEN_EFFORT = "omnigent.copilot_terminal_effort"
SEEN_LABEL_KEYS = (SEEN_MODE, SEEN_PERMISSION, SEEN_EFFORT)

# The form of Copilot that each harness of the runner is; the server asks only for Copilot.
_FORMS = {"copilot": "copilot", "acp": "acp:copilot-cli", "copilot-native": "copilot-native"}
_BUSY = "GitHub Copilot is working. Wait until it has finished, or stop it, then change the mode."
_LOOK_S = 1.0


async def change_mode(
    conv: Conversation,
    labels: dict[str, str],
    store: ConversationStore,
    runner_router: Any,
) -> None:
    """Store the mode in *labels* and end the idle Copilot, which starts in it again.

    The new mode is stored first, so nothing can start in the old one in between. A refusal
    puts the old one back.
    """
    from omnigent._fork.copilot_mode_report import shown_mode
    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.server.routes._sessions import helpers, orchestration

    if (
        orchestration._session_is_moving(conv.id)
        or orchestration._session_is_starting(conv.id)
        or helpers._session_status_from_cache(conv.id, conv.live_status) == "running"
    ):
        raise OmnigentError(_BUSY, code=ErrorCode.CONFLICT)
    before = {key: conv.labels.get(key) for key in (*labels, *SEEN_LABEL_KEYS)}
    # Held, with no await since the checks: a message meanwhile would reach the old client.
    with orchestration._mark_session_moving(conv.id), _mark_changing(conv.id):
        await _write(store, conv.id, {**dict.fromkeys(SEEN_LABEL_KEYS), **labels})
        try:
            # Without a runner nothing runs, and the first start reads the labels. A sub-agent
            # runs on the runner of a session above it.
            if (
                conv.runner_id is not None
                or conv.kind == "sub_agent"
                or await helpers._session_change_runner_resolvable(conv.id, runner_router)
            ):

                async def ask(wanted: Mapping[str, str | None]) -> Any:
                    event = {"type": "permission_mode_change", "labels": wanted}
                    return await helpers._forward_session_change_to_runner(
                        conv.id, runner_router, event
                    )

                answer = await ask(labels)
                if answer is None:
                    # Only the answer may be lost: the runner must not keep the new mode.
                    await ask({key: before[key] for key in labels})
                _require_released(answer)
        except BaseException:
            await _write(store, conv.id, before)
            raise
    helpers._publish_permission_mode(conv.id, shown_mode(labels[MODE], labels[EXECUTION]))


# The chats whose mode is being changed. They count as moving, so that no message starts.
_changing: set[str] = set()


@contextlib.contextmanager
def _mark_changing(session_id: str) -> Iterator[None]:
    _changing.add(session_id)
    try:
        yield
    finally:
        _changing.discard(session_id)


def moving_refusal(session_id: str) -> str | None:
    """What a message sent during a mode change is told, ``None`` without such a change."""
    if session_id in _changing:
        return "The mode is being changed; send it again in a moment."
    return None


async def _write(
    store: ConversationStore, session_id: str, labels: Mapping[str, str | None]
) -> None:
    """Set *labels*; ``None`` removes one."""
    import asyncio

    kept = {key: value for key, value in labels.items() if value is not None}
    if kept:
        await asyncio.to_thread(store.set_labels, session_id, kept)
    for key in labels.keys() - kept.keys():
        await asyncio.to_thread(store.delete_label, session_id, key)


def _require_released(answer: Any) -> None:
    from omnigent.errors import ErrorCode, OmnigentError

    if answer is None:
        raise OmnigentError(
            "The mode did not change: this chat's computer is not connected. Connect it and try "
            "again.",
            code=ErrorCode.RUNNER_UNAVAILABLE,
        )
    if answer.status_code == 409:
        raise OmnigentError(_BUSY, code=ErrorCode.CONFLICT)
    # An older runner answers 204 and changes nothing.
    if answer.status_code != 200:
        raise OmnigentError(
            "The mode did not change: this chat's computer could not end GitHub Copilot. Update "
            "Omnigent on that computer, or fork the chat with the mode you want.",
            code=ErrorCode.RUNNER_UNAVAILABLE,
        )


async def restart_in_mode(
    session_id: str,
    harness: str,
    labels: object,
    release_client: Callable[[str], Awaitable[Response]],
) -> Response:
    """End the session's idle Copilot, and keep the mode in *labels* for the next client.

    :param labels: The mode labels as the server stores them; ``None`` removes one. The server
        has checked who may choose them.
    :param release_client: Ends the client of the SDK or ACP, which the runner starts with the
        labels it remembers. A terminal reads them from the server at each launch.
    """
    from fastapi.responses import JSONResponse

    from omnigent._fork.copilot_native_clear import end_idle_terminal, name_new_chat
    from omnigent._fork.held_posts import drop_waiting
    from omnigent.runtime.launch_contributions import note_session_labels, session_launch_state

    known = {
        LABEL: (None, _FORMS[harness]),
        MODE: (None, *PERMISSION_MODES),
        EXECUTION: (None, *EXECUTION_MODES),
    }
    if (
        not isinstance(labels, dict)
        or labels.keys() != known.keys()
        or any(labels[key] not in values for key, values in known.items())
    ):
        return JSONResponse(status_code=400, content={"error": "invalid_input"})
    if harness == "copilot-native":
        # `omnigent copilot`, which showed the terminal, opens this chat's next one.
        refusal = await end_idle_terminal(session_id)
        return refusal or await name_new_chat(session_id, session_id)
    answer = await release_client(session_id)
    state = session_launch_state(session_id)
    if answer.status_code == 200:
        # A plan that is chosen again must not end by the report about the plan before.
        drop_waiting(session_id, "mode")
    if answer.status_code == 200 and state is not None:
        merged = {**state.labels, **labels}
        note_session_labels(session_id, {k: v for k, v in merged.items() if v is not None})
    return answer


def note_plan_left(session_id: str) -> None:
    """Start the next client of the SDK or ACP behind the plan, as the server's labels will say.

    The permission mode stays the one that a person chose.
    """
    from omnigent.runtime.launch_contributions import note_session_labels, session_launch_state

    state = session_launch_state(session_id)
    if state is not None and state.labels.get(EXECUTION) == "plan":
        note_session_labels(session_id, {**state.labels, EXECUTION: EXECUTION_MODES[0]})


def _mode_in_effect(chosen: Modes, recorded: Mapping[str, str]) -> tuple[str, str]:
    """The name of the mode a terminal is in, and its permission mode.

    :param chosen: What it was started in. It cannot loosen the permission mode: beyond the
        chosen one every call still becomes a card.
    :param recorded: What Copilot recorded since, by the field that holds it.
    """
    from omnigent._fork.copilot_mode_report import shown_mode

    now = _typed_permission(recorded) or chosen.permission
    permission = min(chosen.permission, now, key=PERMISSION_MODES.index)
    return shown_mode(permission, recorded.get("newMode", chosen.execution)), permission


def _typed_permission(recorded: Mapping[str, str]) -> str | None:
    return _RECORDED_PERMISSION.get(recorded.get("allowAllPermissionMode", ""))


def _page_decides(module: Any, typed: str, counts: str) -> Any:
    """Say in the chat that the terminal shows a looser mode, *typed*, than the one that counts."""
    name = f"copilot:{secrets.token_hex(16)}"
    return module._MirrorItem(
        uuid=name,
        item_type="error",
        item_data={
            "source": "execution",
            "code": "permission_mode_not_applied",
            "level": "info",
            "message": (
                f"GitHub Copilot's terminal says {_SHOWN_PERMISSION[typed]}, but this chat stays "
                f"in {_SHOWN_PERMISSION[counts]}: only the mode chosen on the page counts."
            ),
        },
        response_id=name,
    )


_EFFORT = "reasoningEffort"
# The field to read, in each kind of record.
_FIELDS = {
    "session.mode_changed": "newMode",
    "session.permissions_changed": "allowAllPermissionMode",
    "session.start": _EFFORT,
    "session.resume": _EFFORT,
    "session.model_change": _EFFORT,
}


def _read_on(events_file: Path, start: int, began: float, recorded: dict[str, str]) -> int:
    """Add to *recorded* what stands behind *start*; return where to read on.

    :param began: When this launch began. A resumed recording also holds the modes of earlier
        ones, and Copilot does not record that it starts in its default mode again.
    """
    from omnigent._fork.copilot_native_state import _lines

    try:
        if events_file.stat().st_size < start:
            # Copilot took a withdrawn turn out of the file.
            start = 0
        for end, _, record in _lines(events_file, start):
            start = end
            field = _FIELDS.get(str(record.get("type"))) if record is not None else None
            if record is None or field is None or not isinstance(record.get("data"), dict):
                continue
            value = record["data"].get(field)
            if isinstance(value, str) and (field == _EFFORT or _written_at(record) >= began):
                recorded[field] = value
    except FileNotFoundError:
        return 0
    return start


def _written_at(record: Mapping[str, Any]) -> float:
    try:
        return datetime.fromisoformat(record["timestamp"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return 0.0


async def report_terminal(
    module: Any, connection: Mapping[str, Any], bridge_dir: Path, events_file: Path
) -> None:
    """Tell the page the mode and effort of the terminal, now and whenever they change.

    :param module: The forwarder.
    :param connection: What the mirror was started with.
    """
    import asyncio

    from omnigent._fork.copilot_native_approvals import hooks_of
    from omnigent._fork.copilot_native_hook_watch import _watches
    from omnigent._fork.held_posts import HeldClient
    from omnigent.cli_auth import open_server_client

    watch = _watches.get(bridge_dir)
    began = watch.began if watch is not None else 0.0
    recorded: dict[str, str] = {}
    start = 0
    shown: dict[str, object] | None = None
    told: str | None = None
    planned = False
    while True:
        try:
            start = await asyncio.to_thread(_read_on, events_file, start, began, recorded)
            hooks = hooks_of(bridge_dir)
            # A terminal started without a mode asks for each call.
            chosen = (hooks.modes if hooks is not None else None) or Modes()
            mode, permission = _mode_in_effect(chosen, recorded)
            now: dict[str, object] = {
                "permission_mode": mode,
                "terminal_permission": permission,
                "reasoning_effort": recorded.get(_EFFORT),
            }
            if recorded.get("newMode") == "plan":
                planned = now[PLAN_AGAIN] = True
            elif (planned or chosen.execution == "plan") and (
                recorded.get("newMode") == "interactive"
            ):
                now[PLAN_LEFT] = True
            typed = _typed_permission(recorded)
            looser = typed if typed not in (None, permission) else None
            if now != shown or looser != told:
                async with open_server_client(
                    connection["base_url"],
                    headers=connection["headers"],
                    auth=connection.get("auth"),
                    timeout=module._POST_TIMEOUT_S,
                ) as client:
                    answer = await HeldClient(client).post(
                        f"/v1/sessions/{connection['session_id']}/events",
                        json={"type": "external_permission_mode_change", "data": now},
                    )
                    if answer.is_success or answer.is_client_error:
                        shown = now
                    if looser is not None and looser != told:
                        await module._post_conversation_item(
                            client,
                            session_id=connection["session_id"],
                            item=_page_decides(module, looser, permission),
                        )
                    told = looser
        except Exception:
            _logger.warning("copilot-native: could not report the mode", exc_info=True)
        await asyncio.sleep(_LOOK_S)


def _keep_reported_mode(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """Keep what Copilot reports apart from the mode a person chose."""

    @functools.wraps(original)
    async def persist(session_id: str, conv: Conversation, body: Any, store: Any) -> None:
        from omnigent._fork.copilot_mode_report import SHOWN_MODES
        from omnigent._wrapper_labels import COPILOT_NATIVE_WRAPPER_VALUE, WRAPPER_LABEL_KEY
        from omnigent.errors import ErrorCode, OmnigentError
        from omnigent.server.routes._sessions import helpers
        from omnigent.util.reasoning_effort import COPILOT_NATIVE_EFFORTS

        # The label names the form, also of a custom agent, whose terminal has no wrapper label.
        form, wrapper = conv.labels.get(LABEL), conv.labels.get(WRAPPER_LABEL_KEY)
        if wrapper != COPILOT_NATIVE_WRAPPER_VALUE and not (
            form in (_FORMS["copilot"], _FORMS["acp"])
            or (form == _FORMS["copilot-native"] and wrapper is None)
        ):
            await original(session_id, conv, body, store)
            return
        mode, effort = body.data.get("permission_mode"), body.data.get("reasoning_effort")
        if mode not in SHOWN_MODES:
            raise OmnigentError(
                f"permission_mode must be one of {list(SHOWN_MODES)}", code=ErrorCode.INVALID_INPUT
            )
        permission = body.data.get("terminal_permission")
        seen = {
            SEEN_MODE: mode,
            SEEN_PERMISSION: permission if permission in PERMISSION_MODES else None,
            SEEN_EFFORT: effort if effort in COPILOT_NATIVE_EFFORTS else None,
        }
        # As for Claude Code and Codex, the next start goes on behind an approved plan, with the
        # permission mode that a person chose, and in a plan that a person went back to: that is
        # stricter, so it needs no right. A report during a change is about the mode before.
        stored = conv.labels.get(EXECUTION)
        if stored is not None and session_id not in _changing:
            if body.data.get(PLAN_AGAIN) is True:
                seen[EXECUTION] = "plan"
            elif body.data.get(PLAN_LEFT) is True and stored == "plan":
                seen[EXECUTION] = EXECUTION_MODES[0]
        if seen != {key: conv.labels.get(key) for key in seen}:
            await _write(store, session_id, seen)
            helpers._publish_permission_mode(session_id, mode)

    return persist


def _frame_mode_report(original: Callable[..., Any], _module: object) -> Callable[..., Any]:
    """Hand the mode that the SDK or ACP reports to the runner."""

    @functools.wraps(original)
    def translate(self: Any, event: Any, ctx: Any) -> Any:
        from omnigent._fork.copilot_mode_report import ModeFrame, ModeReport

        if isinstance(event, ModeReport):
            ctx.emit(ModeFrame(permission_mode=event.mode, plan_left=event.plan_left))
            return None
        return original(self, event, ctx)

    return translate


register(
    Patch(
        "omnigent.runtime.harnesses._executor_adapter",
        "ExecutorAdapter._translate_event",
        _frame_mode_report,
        "96a4c9a517b4b612",
        "the page shows that a chat of the SDK or ACP left its plan",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.server.routes._sessions.helpers",
        "_persist_external_permission_mode_change",
        _keep_reported_mode,
        "1d124da0133b3de9",
        "a mode changed in Copilot's terminal is shown; only a plan's end or return is kept",
    )
)
