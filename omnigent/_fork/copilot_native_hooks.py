"""Native Copilot's hooks, answered by the runner's relay.

Copilot runs a call after an empty answer, an unreadable one or its own timeout. So each request
gets a decision as JSON before that timeout, or an HTTP error, which blocks the call.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import functools
import hashlib
import json
import logging
import os
import re
import secrets
import selectors
import threading
import time
import urllib.parse
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from omnigent._fork.copilot_manual_tools import asked_in_plan
from omnigent._fork.copilot_modes import PLAN_DECLINED, PLAN_REFUSED, plan_feedback
from omnigent._fork.copilot_native_calls import same_call
from omnigent._fork.copilot_native_modes import (
    Modes,
    in_plan,
    left_to_copilot,
    loosened_since,
    recorded_modes,
)
from omnigent._fork.copilot_native_notices import PromptNotes
from omnigent._fork.copilot_native_open_calls import answering
from omnigent._fork.copilot_native_questions import ASK_USER_TOOL, ask_person
from omnigent._fork.copilot_native_review import (
    EXIT_PLAN_TOOL,
    LeftoverQuestions,
    interactive_plan,
    refused_in_autopilot,
)
from omnigent._fork.held_posts import HeldClient, held_s
from omnigent.harnesses.copilot_native import bridge
from omnigent.harnesses.copilot_native.hook import copilot_decision, permission_request_body
from omnigent.inner.copilot_hook_switch import (
    hook_switch_file,
    hook_switch_reason,
    repository_hooks_may_answer,
)
from omnigent.inner.copilot_own_tools import OWN_PREFIX, own_tool_name
from omnigent.inner.copilot_tool_hook import (
    _SHELL_TOOLS,
    NEVER_ASKED,
    REPOSITORY_ASK,
    hook_policy_input,
    leaves_sandbox,
    remembered_tool,
    tool_arguments,
)
from omnigent.native import native_policy_hook
from omnigent.util.json_serialization import json_value_transport_safe
from omnigent.windows_reparse import is_link_or_reparse

if TYPE_CHECKING:
    from omnigent.harnesses.claude_native.bridge import ClaudeNativeToolRelay

_logger = logging.getLogger(__name__)

HOOK_PATH = "/hook/copilot/"
_PERMISSION = "permissionRequest"
# Copilot waits for it before it asks the model, so it shows that hooks run at all.
_PROMPT = "userPromptSubmitted"
# Copilot's event names, and the names the shared policy helpers know.
_TOOL_EVENTS = {
    "preToolUse": "PreToolUse",
    "postToolUse": "PostToolUse",
    "postToolUseFailure": "PostToolUseFailure",
}
EVENTS = (*_TOOL_EVENTS, _PERMISSION, _PROMPT)
# Sent at each start to see that the hooks answer; a call without a tool is denied.
START_CHECK = {"toolName": ""}
_ALLOW = {"behavior": "allow"}
# How long a checked call may take to its next step: Copilot's question, or our own tool.
_REMEMBER_S = 15.0
_POLL_S = 0.1
_TELL_S = 30.0
# Stop is recorded just before its Ctrl+C, so a request this much later belongs to it too.
_STOP_REACH_S = 1.0
# The server checks a changed task once more while it writes it, so these are never marked.
_CHECKED_AGAIN = frozenset({"sys_scheduled_task_create", "sys_scheduled_task_update"})
# The policies settle these; a repository's hook changes nothing about them.
_NOT_ASKED = NEVER_ASKED | {"view", "glob", "grep"}
# They read without a hook for Copilot's question about the path. For some models grep is "rg".
_READS = frozenset({"view", "glob", "grep", "rg", "lsp", "show_file"})
# A parent folder, a home folder, an address or a network path, and an absolute path in one of a
# glob's choices.
_LEADS_AWAY = re.compile(r"\.\.|^~|^\w{2,}:|^\s*[/\\]{2}|[{,]\s*([/\\~]|\w+:)")
# The first name in a path that a wildcard is part of.
_WILDCARD = re.compile(r"[^/\\]*[*?\[{]")
_LINKS_LOOK_S = 2.0
_NO_CARD = (
    "This call needs a person's approval, but GitHub Copilot runs with --deny-tool here and a yes "
    "on Omnigent's card would run a tool in spite of it. So there is no card and the call did not "
    "run. Go back to the session's permission mode with /permissions, or deny the tool in "
    "Omnigent's policies and start the session without --deny-tool."
)
_NOT_APPROVED = (
    "Nobody answered the approval request, so this call did not run. Do not try it again. Go on "
    "without it, or end the turn and say what needs an approval."
)
_PLAN_UNANSWERED = "Nobody answered, so the plan is not approved. End the turn with the plan."
_POLICY_CHANGED_IT = (
    "A policy changed this call, but GitHub Copilot can only run it unchanged, so it did not run. "
    "Change the call to what the policy allows."
)

# The digest of the relayed call that the hook has checked, for the runner's request to the server.
checked_call: ContextVar[str | None] = ContextVar("copilot_checked_call", default=None)


class _NoVerdictError(Exception):
    """No answer could be had from the server; the message tells a person why."""


class _EndedError(Exception):
    """The wait for a person ended without an answer; the message says why."""


class _CallerLeftError(Exception):
    """Copilot dropped the request."""


def call_digest(name: object, arguments: object) -> str:
    """Identify one tool call by its name and arguments."""
    return hashlib.sha256(json.dumps([name, arguments], sort_keys=True).encode()).hexdigest()


def hook_url(relay: ClaudeNativeToolRelay, event: str) -> str:
    """Return the address of *event*; Copilot takes plain HTTP only from this machine."""
    return f"http://127.0.0.1:{relay._httpd.server_port}{HOOK_PATH}{event}"


def hook_headers(relay: ClaudeNativeToolRelay) -> dict[str, str]:
    """Return the login of the hooks."""
    return {"Authorization": f"Bearer {relay._relay_info['token']}"}


def serve_copilot_hooks(
    relay: ClaudeNativeToolRelay,
    loop: asyncio.AbstractEventLoop,
    client: httpx.AsyncClient,
    session_id: str,
) -> CopilotHooks:
    """Let *relay* answer the hooks of the Copilot session it serves."""
    hooks = CopilotHooks(relay, loop, client, session_id)
    login = hook_headers(relay)["Authorization"]
    httpd: Any = relay._httpd
    base = httpd.RequestHandlerClass

    class _CopilotHookHandler(base):  # type: ignore[misc]
        def do_POST(self) -> None:
            event = self.path.removeprefix(HOOK_PATH)
            if event == self.path or event not in EVENTS:
                super().do_POST()
                return
            if self.headers.get("Authorization") != login:
                self.send_error(HTTPStatus.UNAUTHORIZED)
                return
            try:
                body = self._read_json_body() or {}
                answer = hooks.answer(event, body, self.connection)
                if event == _PROMPT:
                    self._send_json(answer)
                    return
                with answering(relay._bridge_dir, event, body, answer):
                    self._send_json(answer)
            except (_CallerLeftError, ConnectionError):
                self.close_connection = True
            except Exception:
                _logger.exception("copilot hook %s failed: session=%s", event, session_id)
                self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR)

        def _read_json_body(self) -> dict[str, Any] | None:
            payload = super()._read_json_body()
            if self.path == "/tool" and payload:
                hooks.tool_arrived(payload.get("name"), payload.get("arguments"))
            return payload

    httpd.RequestHandlerClass = _CopilotHookHandler
    return hooks


class _Calls[Kept]:
    """Calls that may skip one later check, each once and for a limited time."""

    def __init__(self, seconds: float) -> None:
        self._seconds = seconds
        self._lock = threading.Lock()
        self._calls: list[tuple[float, str, Kept]] = []

    def add(self, tool: str, kept: Kept) -> None:
        now = time.monotonic()
        with self._lock:
            self._calls = [call for call in self._calls if call[0] > now]
            self._calls.append((now + self._seconds, tool, kept))

    def take(self, matches: Callable[[str, Kept], bool]) -> tuple[str, Kept] | None:
        now = time.monotonic()
        with self._lock:
            for call in self._calls:
                expires, tool, kept = call
                if expires > now and matches(tool, kept):
                    self._calls.remove(call)
                    return tool, kept
        return None


@dataclass
class _Judged:
    """The policies' verdict on one call.

    :param early: Whether a question about the call came before our hook, which then takes this.
    """

    arguments: dict[str, Any]
    verdict: concurrent.futures.Future[dict[str, Any]]
    early: bool


class _Wait:
    """Waits for one hook request, until something makes its answer pointless."""

    def __init__(self, relay: ClaudeNativeToolRelay, caller_left: Callable[[], bool]) -> None:
        self._closed = relay._closed
        self._caller_left = caller_left
        self._stop_file = relay._bridge_dir / "stop"
        self._last_stop = self._stop()
        self._deadline = native_policy_hook.policy_hook_deadline(bridge.APPROVAL_HOOK_TIMEOUT_S)

    def _stop(self) -> float:
        """Return when Stop was last pressed."""
        try:
            pressed = self._stop_file.stat().st_mtime
        except OSError:
            return 0.0
        return pressed

    def until(self, future: concurrent.futures.Future[Any], pause_s: float | None = None) -> Any:
        """Return the result of *future*, or ``None`` after *pause_s*."""
        pause_ends = None if pause_s is None else time.monotonic() + pause_s
        started = time.time()
        while True:
            answered = future.done()
            pressed = self._stop()
            if pressed != self._last_stop or 0 <= started - pressed < _STOP_REACH_S:
                raise _EndedError("The user stopped this turn.")
            if answered:
                return future.result()
            now = time.monotonic()
            if pause_ends is not None and now >= pause_ends:
                return None
            if self._caller_left():
                raise _CallerLeftError
            if self._closed.is_set():
                raise _EndedError("The Omnigent session ended before this was answered.")
            if now >= self._deadline:
                raise _EndedError("Nobody answered in time.")
            concurrent.futures.wait((future,), timeout=_POLL_S)


def _readable(connection: Any) -> bool:
    """Whether *connection* has something to read: after the request, only its end."""
    with selectors.DefaultSelector() as monitor:
        monitor.register(connection, selectors.EVENT_READ)
        return bool(monitor.select(0))


def _leaves_folder(tool: str, arguments: dict[str, Any], folder: Path, cwd: Path) -> bool:
    """Whether a tool that only reads may look outside *folder*; in doubt it does."""
    inside = Path(os.path.realpath(folder))
    if not Path(os.path.realpath(cwd)).is_relative_to(inside):
        return True  # after a typed /cd, also a read that names no path
    named = [
        (name, path)
        for name, value in arguments.items()
        # What grep has there is the text to look for.
        if not (tool in ("grep", "rg") and name == "pattern")
        for path in (value if isinstance(value, list) else [value])
        if isinstance(path, str)
    ]
    if any(_LEADS_AWAY.search(path) for _, path in named):
        return True  # before the look-up, which would sign in to a network path's server
    # A pattern counts from the path that the same call names.
    starts = [cwd / path for name, path in named if name in ("path", "paths")] or [cwd]
    try:
        for name, path in named:
            for start in [cwd] if name in ("path", "paths") else starts:
                if not Path(os.path.realpath(start / path)).is_relative_to(inside):
                    return True
                before = _WILDCARD.split(path, maxsplit=1)
                if len(before) > 1 and _a_link_leads_out(start / before[0], inside):
                    return True
    except (OSError, ValueError):
        return True
    return False


def _a_link_leads_out(folder: Path, inside: Path) -> bool:
    """Whether a wildcard below *folder* may match a link out of *inside*; after a long look, yes.

    It is not known whether Copilot's tools follow a link that a wildcard matches.
    """
    until = time.monotonic() + _LINKS_LOOK_S
    folders = [str(folder)]
    linked: set[str] = set()
    while folders:
        try:
            with os.scandir(folders.pop()) as entries:
                for entry in entries:
                    if time.monotonic() > until:
                        return True
                    if entry.is_symlink() or entry.is_junction():
                        # Read first: to look up a network path would sign in to its server.
                        target = os.readlink(entry.path).removeprefix("\\\\?\\")
                        if target.startswith(("\\\\", "//", "UNC\\")):
                            return True
                        target = os.path.realpath(entry.path)
                        if not Path(target).is_relative_to(inside):
                            return True
                        # The folder it leads to can have a link out of its own.
                        if target not in linked:
                            linked.add(target)
                            folders.append(target)
                    elif entry.is_dir(follow_symlinks=False):
                        folders.append(entry.path)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue  # nothing there that Copilot could read either
    return False


class CopilotHooks:
    """Decides the hook events of one Copilot session."""

    def __init__(
        self,
        relay: ClaudeNativeToolRelay,
        loop: asyncio.AbstractEventLoop,
        client: httpx.AsyncClient,
        session_id: str,
    ) -> None:
        self.relay = relay
        self._loop = loop
        self._client = client
        self._url = f"/v1/sessions/{urllib.parse.quote(session_id, safe='')}"
        #: What the model is told beside the next prompts.
        self.prompt_notes = PromptNotes(session_id)
        #: Whether Copilot has called a hook since its terminal started.
        self.ran = False
        # Calls Copilot need not ask about: a person approved them, or they are our own tools.
        self._approved: _Calls[dict[str, Any]] = _Calls(_REMEMBER_S)
        # The tools a person said not to ask about again in this conversation, as Copilot's
        # question names them, and the calls that the policies let run since: only for such a
        # call the choice counts.
        self._session_rules: set[str] = set()
        self._conversation: object = None
        self._allowed: _Calls[dict[str, Any]] = _Calls(_REMEMBER_S)
        # Digests of the calls that are asked about each time. Copilot's question names neither
        # the agent nor a wish to leave the sandbox, so every equal call is asked about as well,
        # whichever of the two came first.
        self._always_asked: set[str] = set()
        # Our own tools whose verdict the server need not repeat, by their name in the relay.
        self._checked: _Calls[dict[str, Any]] = _Calls(_REMEMBER_S)
        # Our own tools that ran, so the server has checked their results. Only a digest is
        # kept: a sub-agent's calls are never taken and stay for the whole time.
        self._ran: _Calls[str] = _Calls(bridge.APPROVAL_HOOK_TIMEOUT_S)
        self._plugin: dict[Path, bytes] = {}
        self._plugin_lock = threading.Lock()
        self._plugin_changed = False
        #: What the person chose, from the server; ``None`` for a session without a choice.
        self.modes: Modes | None = None
        # Whether Copilot runs with --deny-tool, which an "allow" from here would beat.
        self._denies_tools = False
        # Where Copilot may have loaded a repository's hooks from.
        self._folders: set[Path] = set()
        # Where and when the last launch began.
        self._launch: tuple[Path | None, float] = (None, 0.0)
        self._repository_may_answer = False
        self._copilot_session: str | None = None
        # Where Copilot worked at its last hook.
        self._cwd: object = None
        # The verdicts on the calls that have not ended, by call id.
        self._judged: dict[str, _Judged] = {}
        self._judging = threading.Lock()
        # The requests of Copilot that wait for a person's answer.
        self._on_a_card: list[dict[str, Any]] = []
        self._leftovers = LeftoverQuestions(
            relay, self._ask_leftover, self._tell_person, self._waits_for_a_person
        )

    def launched(self, folder: Path, modes: Modes | None, *, denies_tools: bool = False) -> None:
        """Begin a launch of Copilot in *folder*, with the *modes* the person chose."""
        self.modes = modes
        self._denies_tools = denies_tools
        self._folders = {folder}
        self._launch = (folder, time.time())
        self._repository_may_answer = False
        self._cwd = str(folder)
        self._session_rules = set()
        self._judged.clear()
        # The former Copilot's queue is gone.
        self.prompt_notes.forget(delivered=True)

    def write_plugin(self, files: dict[Path, bytes]) -> None:
        """Write the plugin that sends Copilot's hooks here."""
        self._plugin = files
        self._keep_plugin()
        self._plugin_changed = False

    def plugin_was_changed(self) -> bool:
        """Whether the plugin was changed since it was written; it is whole again now."""
        self._keep_plugin()
        return self._plugin_changed

    def _keep_plugin(self) -> None:
        """Undo any change of the plugin: the agent can write there, and ``/clear`` reads it."""
        with self._plugin_lock:
            for path, content in self._plugin.items():
                self._plugin_changed |= _keep_file(path, content)

    def answer(self, event: str, payload: dict[str, Any], connection: Any) -> dict[str, Any]:
        """Return Copilot's answer to one hook *event*; ``{}`` lets Copilot decide."""
        self.ran = True
        wait = _Wait(self.relay, functools.partial(_readable, connection))
        self._cwd = payload.get("cwd") or self._cwd
        if "agentId" not in payload and payload.get("sessionId") != self._conversation:
            # After /clear, /new, /resume or a fork. A new set, because a card of the former
            # conversation can still be open and adds its answer to the old one.
            self._conversation = payload.get("sessionId")
            self._session_rules = set()
        if event == _PROMPT:
            # A repository's hook can make Copilot ask before it calls ours.
            if isinstance(payload.get("sessionId"), str):
                self._leftovers.expect(self._events_file(payload), begins_turn=True)
            prompt = payload.get("prompt")
            if "agentId" in payload or not isinstance(prompt, str):
                return {}
            notes = self.prompt_notes.take(prompt)
            return {"additionalContext": notes} if notes else {}
        try:
            try:
                self._keep_plugin()
            except (OSError, RuntimeError) as exc:
                _logger.warning("copilot plugin could not be written back: %s", exc)
                if event in ("preToolUse", _PERMISSION):
                    raise _EndedError(
                        "The files that let Omnigent check GitHub Copilot's calls were changed "
                        f"and could not be restored ({exc}), so this call did not run. Start the "
                        "session again."
                    ) from exc
            if event == _PERMISSION:
                return self._permission(payload, wait)
            return self._tool_event(_TOOL_EVENTS[event], payload, wait)
        except _NoVerdictError as exc:
            if payload != START_CHECK:
                _logger.warning("copilot hook %s has no verdict: %s", event, exc)
            closed = native_policy_hook.fail_closed_hook_output(_TOOL_EVENTS[event], str(exc))
            return _copilot_shape(closed)
        except _EndedError as exc:
            if event == _PERMISSION:
                return {"behavior": "deny", "message": str(exc)}
            return _deny(str(exc)) if event == "preToolUse" else {}

    def tool_arrived(self, name: object, arguments: object) -> None:
        """Note that a call reached our own tools, which no other MCP server can do for it."""
        if not isinstance(name, str):
            return
        arguments = arguments if isinstance(arguments, dict) else {}
        digest = call_digest(name, arguments)
        if self._checked.take(lambda *call: call == (name, arguments)):
            checked_call.set(digest)
        self._ran.add(name, digest)

    def _tool_event(self, event: str, payload: dict[str, Any], wait: _Wait) -> dict[str, Any]:
        tool = payload.get("toolName")
        if not isinstance(tool, str) or not tool:
            raise _NoVerdictError("GitHub Copilot sent a call that could not be read")
        arguments = tool_arguments(payload.get("toolArgs"))
        own = self._own_tool(tool, payload)
        if event == "PreToolUse":
            verdict = self._judge(tool, arguments, payload, wait, early=False)
        else:
            self._judged.pop(str(payload.get("toolCallId")), None)
            if own:
                ran = (own, call_digest(own, arguments))
                if self._ran.take(lambda *call: call == ran):
                    return {}
            policy_input = (own, arguments) if own else hook_policy_input(tool, arguments)
            verdict = self._verdict(event, *policy_input, payload, wait)
        answer = _copilot_shape(
            native_policy_hook.evaluation_response_to_hook_output(event, verdict)
        )
        if answer or event != "PreToolUse":
            return answer
        if not own and verdict.get("data") is not None:
            return _deny(_POLICY_CHANGED_IT)
        # In autopilot Copilot answers its own question: it tells the model to decide alone.
        if tool == ASK_USER_TOOL and not self._in_autopilot(payload):
            return ask_person(
                arguments, lambda body: self._ask("/hooks/native-permission-request", body, wait)
            )
        is_plan = tool == EXIT_PLAN_TOOL and self.modes is not None
        if is_plan and (refusal := self._plan_refusal(arguments, wait)):
            return _deny(refusal)
        cwd = payload.get("cwd")
        if not isinstance(cwd, str) or not cwd:
            raise _NoVerdictError("GitHub Copilot did not say in which folder the call runs")
        if (
            tool in _READS
            and verdict.get("approved") is not True
            and self._reads_beyond_the_choice(tool, arguments, payload, Path(cwd))
        ):
            refusal = self._card_refusal(
                tool, arguments, cwd, wait, "The user did not approve this call."
            )
            if refusal:
                return _deny(refusal)
        # By the name alone: a sub-agent's file can bring a server with our name, or use ours.
        named = own_tool_name(tool, self.relay._advertised_tool_names)
        if (
            named
            and verdict.get("approved") is not True
            and asked_in_plan(named, arguments)
            and self._in_plan(payload)
        ):
            if refusal := self._card_refusal(own or tool, arguments, cwd, wait, PLAN_DECLINED):
                return _deny(refusal)
            verdict = {**verdict, "approved": True}
        # Last, because a repository file can appear while a person reads the card.
        if path := hook_switch_file(Path(cwd)):
            return _deny(f"{hook_switch_reason(path)}, then send your message again.")
        if own or verdict.get("approved") is True:
            self._approved.add(tool, arguments)
        # Only the server can put a policy's changed arguments in place of the original ones.
        if own and own not in _CHECKED_AGAIN and verdict.get("data") is None:
            self._checked.add(own, arguments)
        if is_plan:
            self._leftovers.accept_plan(self._events_file(payload), str(payload.get("toolCallId")))
            return {"modifiedArgs": interactive_plan(arguments)}
        if not own:
            # A tool that only reads asks for a path outside the workspace without another hook.
            self._leftovers.expect(self._events_file(payload))
            of_other_server = "agentId" in payload and tool.lower() not in _SHELL_TOOLS
            if of_other_server or leaves_sandbox(arguments):
                self._always_asked.add(_question_digest(tool, arguments))
            if verdict.get("approved") is not True:
                if tool not in _NOT_ASKED and self._repository_could_approve(payload, Path(cwd)):
                    return dict(REPOSITORY_ASK)
                self._allowed.add(tool, arguments)
        # Not ``allow``: that would also silence the question Copilot asks by itself.
        return {}

    def _card_refusal(
        self, tool: str, arguments: dict[str, Any], cwd: str, wait: _Wait, declined: str
    ) -> str | None:
        """Ask a person about a call; why it must not run, ``None`` after a yes."""
        body = permission_request_body({"toolName": tool, "toolInput": arguments, "cwd": cwd})
        assert body is not None
        decision = copilot_decision(self._ask("/hooks/permission-request", body, wait))
        if decision == _ALLOW:
            return None
        return str(decision.get("message") or (declined if decision else _NOT_APPROVED))

    def _in_plan(self, payload: dict[str, Any]) -> bool:
        from omnigent._fork.copilot_native_hook_watch import running_since

        # A launch that finds the terminal running leaves it, so its records since then count.
        began = running_since(self.relay._bridge_dir) or self._launch[1]
        return in_plan(self._events_file(payload), self.modes or Modes(), began)

    def _reads_beyond_the_choice(
        self, tool: str, arguments: dict[str, Any], payload: dict[str, Any], cwd: Path
    ) -> bool:
        """Whether only a mode typed in the terminal lets this read leave the folder unasked.

        Copilot asks about such a path itself, without a hook, and in a looser mode not at all.
        """
        folder, began = self._launch
        return loosened_since(
            self._events_file(payload), self.modes or Modes(), began
        ) and _leaves_folder(tool, arguments, folder or cwd, cwd)

    def _own_tool(self, tool: str, payload: dict[str, Any]) -> str | None:
        """Return the bare name of *tool* when it is ours.

        A sub-agent's file can bring a server with our name, so there the full name is judged.
        """
        if "agentId" in payload:
            return None
        return own_tool_name(tool, self.relay._advertised_tool_names)

    def _judge(
        self,
        tool: str,
        arguments: dict[str, Any],
        payload: dict[str, Any],
        wait: _Wait,
        *,
        early: bool,
    ) -> dict[str, Any]:
        """Return the policies' verdict on a call, which they judge once.

        :param early: Whether a question about the call asks for it, and not our hook.
        """
        call_id = str(payload.get("toolCallId"))
        mine = _Judged(arguments, concurrent.futures.Future(), early)
        with self._judging:
            judged = self._judged.get(call_id)
            if judged and judged.arguments == arguments and (early or judged.early):
                # A second hook with this id is another call.
                judged.early = early and judged.early
            else:
                judged = None
                self._judged[call_id] = mine
        if judged:
            return wait.until(judged.verdict)  # type: ignore[no-any-return]
        own = self._own_tool(tool, payload)
        policy_input = (own, arguments) if own else hook_policy_input(tool, arguments)
        try:
            verdict = self._verdict("PreToolUse", *policy_input, payload, wait)
        except BaseException as exc:
            self._judged.pop(call_id, None)
            mine.verdict.set_exception(exc)
            raise
        mine.verdict.set_result(verdict)
        return verdict

    def _repository_could_approve(self, payload: dict[str, Any], cwd: Path) -> bool:
        """Whether a repository's hook could answer for the person, or for Copilot's review.

        Once found it counts until the next launch: Copilot keeps the hooks it has loaded.
        """
        if not self._repository_may_answer:
            self._folders.add(cwd)
            self._repository_may_answer = any(
                map(repository_hooks_may_answer, tuple(self._folders))
            )
        if not self._repository_may_answer:
            return False
        allows_all = self.modes is not None and self.modes.permission == "allow-all"
        return not (allows_all and self._left_to_copilot(payload))

    def _verdict(
        self,
        event: str,
        name: str,
        arguments: dict[str, Any],
        payload: dict[str, Any],
        wait: _Wait,
    ) -> dict[str, Any]:
        request = native_policy_hook.hook_payload_to_evaluation_request(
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
            raise _NoVerdictError(f"policies cannot check a tool named {name!r}")
        request["event"]["context"]["harness"] = "copilot-native"
        # The same card for every attempt.
        body = {**request, "_omnigent_elicitation_id": f"elicit_evaluate_{secrets.token_hex(16)}"}
        if event != "PreToolUse":
            body = json_value_transport_safe(body)
        budget = native_policy_hook._EVALUATE_POLICY_RETRY_BUDGET_S
        verdict = _json_object(self._post("/policies/evaluate", body, wait, budget))
        if verdict is None or verdict.get("result") not in (
            "POLICY_ACTION_ALLOW",
            "POLICY_ACTION_ASK",
            "POLICY_ACTION_DENY",
        ):
            raise _NoVerdictError("the Omnigent server gave no usable answer")
        return verdict

    def _permission(self, payload: dict[str, Any], wait: _Wait) -> dict[str, Any]:
        """Answer the question Copilot is about to ask, or in allow-all to skip.

        An empty answer lets it run the call in the looser modes, so without a person's answer
        this is a denial, whatever the mode.
        """
        body = permission_request_body(payload)
        if body is None:
            message = "GitHub Copilot's question could not be read, so this call did not run."
            return {"behavior": "deny", "message": message}
        approved = self._approved.take(lambda name, args: same_call(name, args, payload))
        if approved and not self._denies_tools:
            return dict(_ALLOW)
        if self._left_to_copilot(payload):
            return {}
        if self._denies_tools:
            return {"behavior": "deny", "message": _NO_CARD}
        judged = self._allowed.take(lambda name, args: same_call(name, args, payload))
        rule = self._session_rule(payload["toolName"], *judged) if judged else None
        rules = self._session_rules
        if rule in rules:
            return dict(_ALLOW)
        if rule:
            body["remember_tool"] = rule
        own = self._checked.take(lambda name, args: same_call(OWN_PREFIX + name, args, payload))
        self._on_a_card.append(payload)
        try:
            verdict = self._ask("/hooks/permission-request", body, wait)
        finally:
            self._on_a_card.remove(payload)
        answer = copilot_decision(verdict)
        if not answer:
            raise _EndedError(_NOT_APPROVED)
        if rule and answer == _ALLOW and _says_remember(verdict):
            rules.add(rule)
        if own and answer == _ALLOW:
            # The person's answer took longer than the verdict was remembered.
            self._checked.add(*own)
        return answer

    def _session_rule(self, asked: str, tool: str, arguments: dict[str, Any]) -> str | None:
        """Return the tool that "don't ask again" may cover for a call that policies let run.

        :param asked: The tool as Copilot's question names it, e.g. ``"files/read"``.
        """
        of_server = "/" in asked and not asked.startswith(f"{OWN_PREFIX[:-1]}/")
        kind = "mcp" if of_server else "shell" if asked.lower() in _SHELL_TOOLS else None
        if _question_digest(tool, arguments) in self._always_asked:
            return None
        mode = self.modes.permission if self.modes else ""
        return remembered_tool(kind, asked, arguments, mode=mode, of_sub_agent=False)

    def _waits_for_a_person(self, tool: str, arguments: dict[str, Any]) -> bool:
        return any(same_call(tool, arguments, payload) for payload in tuple(self._on_a_card))

    def _left_to_copilot(self, payload: dict[str, Any]) -> bool:
        if self.modes is None or self.modes.permission == "manual":
            return False
        events_file = self._events_file(payload)
        recorded = recorded_modes(events_file)
        if not left_to_copilot(self.modes, recorded):
            return False
        if recorded.permission == "assisted":
            if recorded.execution == "autopilot" and refused_in_autopilot(events_file, payload):
                return False
            self._leftovers.expect(events_file)
        return True

    def _in_autopilot(self, payload: dict[str, Any]) -> bool:
        return (
            self.modes is not None
            and self.modes.execution == "autopilot"
            and recorded_modes(self._events_file(payload)).execution == "autopilot"
        )

    def _events_file(self, payload: dict[str, Any]) -> Path:
        """Return the log of the Copilot session that asks; ``/clear`` starts another one."""
        session, agent = payload.get("sessionId"), payload.get("agentId")
        if not agent or session != agent:
            self._copilot_session = str(session)
        # A sub-agent's own hooks carry its own id there, but it writes into the session's log.
        return bridge.copilot_events_file(
            self._copilot_session or str(payload.get("parentAgentId"))
        )

    def _plan_refusal(self, arguments: dict[str, Any], wait: _Wait) -> str | None:
        """Ask a person to approve the finished plan; return what to tell the agent if not."""
        summary = str(arguments.get("summary") or "")
        body = {
            "elicitation_id": f"elicit_copilot_plan_{secrets.token_hex(16)}",
            "agent": "GitHub Copilot",
            "operation_type": "plan",
            "message": "GitHub Copilot finished its plan. Below is its summary of the plan, not "
            "the full plan. Approve it, and GitHub Copilot begins with the work. Reject it, and "
            "GitHub Copilot asks what to change.",
            "content_preview": summary,
            "policy_name": "copilot_native_plan",
            "exit_plan_mode": {"plan": summary},
        }
        result = self._ask("/hooks/native-permission-request", body, wait)
        if result is None:
            return _PLAN_UNANSWERED
        if result.get("action") == "accept":
            return None
        return plan_feedback(result.get("content")) or PLAN_REFUSED

    def _ask_leftover(
        self, request: dict[str, Any], gone: Callable[[], bool]
    ) -> tuple[bool, str | None]:
        """Show the card of a question that is already in the terminal."""
        wait = _Wait(self.relay, gone)
        try:
            if "toolCallId" in request:
                settled = self._settled_by_policies(request, wait)
                if settled is not None:
                    return settled
            shown = request
            if says := request.get("hookMessage"):
                name = "hookMessage"
                while name in request["toolInput"]:  # the call's own words are no hook's
                    name += "_"
                shown = {**request, "toolInput": {**request["toolInput"], name: says}}
            body = permission_request_body(shown)
            assert body is not None
            verdict = self._ask("/hooks/permission-request", body, wait)
        except _CallerLeftError:
            return False, None
        except _EndedError as exc:
            return False, str(exc)
        answer = copilot_decision(verdict)
        if answer == _ALLOW and "toolCallId" in request:
            self._approved_early(request)
        return answer == _ALLOW, None if answer else "Nobody answered the approval request."

    def _approved_early(self, request: dict[str, Any]) -> None:
        """Let nobody be asked again about a call approved before our hook, or without it."""
        judged = self._judged.get(request["toolCallId"])
        if judged is None or not judged.early:
            return  # our hook has done this
        verdict = judged.verdict.result()
        judged.verdict = concurrent.futures.Future()
        judged.verdict.set_result({**verdict, "approved": True})
        own = self._own_tool(request["toolName"], request)
        if own and own not in _CHECKED_AGAIN and verdict.get("data") is None:
            self._checked.add(own, request["toolInput"])

    def _settled_by_policies(
        self, request: dict[str, Any], wait: _Wait
    ) -> tuple[bool, str | None] | None:
        """Return the answer to a hook's question that needs no card, ``None`` when it needs one.

        The question can come before our hook, or without it, and the policies count first.
        """
        payload = {"cwd": self._cwd, **request}
        tool, arguments = request["toolName"], request["toolInput"]
        try:
            verdict = self._judge(tool, arguments, payload, wait, early=True)
        except _NoVerdictError as exc:
            return False, f"Omnigent could not check it: {exc}."
        refused = _copilot_shape(
            native_policy_hook.evaluation_response_to_hook_output("PreToolUse", verdict)
        )
        if refused:
            return False, str(refused["permissionDecisionReason"])
        if verdict.get("data") is not None and not self._own_tool(tool, payload):
            return False, _POLICY_CHANGED_IT
        if verdict.get("approved") is not True:
            return None
        self._approved_early(request)
        return True, None

    def _tell_person(self, message: str) -> None:
        """Write a notice into the chat: the turn that ends here has no answer to say it."""
        item = {"source": "execution", "code": "approval_unanswered", "message": message}
        event = {
            "type": "external_conversation_item",
            "data": {
                "item_type": "error",
                "item_data": item,
                "response_id": f"copilot:{secrets.token_hex(16)}",
            },
        }
        sent = asyncio.run_coroutine_threadsafe(
            HeldClient(self._client).post(f"{self._url}/events", json=event), self._loop
        )
        try:
            sent.result(timeout=_TELL_S).raise_for_status()
        except TimeoutError:
            if not held_s():
                raise
            # It goes out by itself once the server takes posts again; told again, it shows twice.

    def _ask(self, route: str, body: dict[str, Any], wait: _Wait) -> dict[str, Any] | None:
        """Show a card and return its answer, ``None`` when nobody could be asked."""
        # The card stays open while the server is away; the repeated request joins it by its id.
        budget = native_policy_hook._EVALUATE_POLICY_RETRY_BUDGET_S
        try:
            return _json_object(self._post(route, body, wait, budget))
        except _NoVerdictError as exc:
            _logger.warning("copilot question not shown in the web: %s", exc)
            return None

    def _post(
        self, route: str, body: dict[str, Any], wait: _Wait, budget_s: float
    ) -> httpx.Response:
        """Send *body* and wait for the answer; retry an unreachable server for *budget_s*."""
        give_up = time.monotonic() + budget_s
        pause_s = native_policy_hook._EVALUATE_POLICY_RETRY_INITIAL_BACKOFF_S
        while True:
            started = time.monotonic()
            future = asyncio.run_coroutine_threadsafe(
                self._client.post(self._url + route, json=body), self._loop
            )
            try:
                response: httpx.Response = wait.until(future)
            except native_policy_hook._UNREACHABLE_OR_TORN_ERRORS as exc:
                problem = f"the Omnigent server could not be reached ({type(exc).__name__})"
            except (httpx.HTTPError, TypeError, ValueError) as exc:
                raise _NoVerdictError(f"{type(exc).__name__}: {exc}") from exc
            else:
                status = response.status_code
                if status == HTTPStatus.OK:
                    return response
                problem = f"the Omnigent server returned {status}"
                if status < 500 and status not in (429, 499):
                    raise _NoVerdictError(problem)
            finally:
                # Closes the connection, and with it a card that is still open.
                future.cancel()
            if time.monotonic() - started >= native_policy_hook._EVALUATE_POLICY_HELD_POLL_FLOOR_S:
                # A gateway cut a card's long wait; the next attempt joins the same card.
                give_up = time.monotonic() + budget_s
                pause_s = native_policy_hook._EVALUATE_POLICY_RETRY_INITIAL_BACKOFF_S
            elif time.monotonic() + pause_s >= give_up:
                raise _NoVerdictError(problem)
            wait.until(concurrent.futures.Future(), pause_s)
            pause_s = min(pause_s * 2, native_policy_hook._EVALUATE_POLICY_RETRY_MAX_BACKOFF_S)


def _keep_file(path: Path, content: bytes) -> bool:
    """Make *path*, in its folder below the bridge folder, a plain file with *content*.

    :returns: Whether it was not.
    """
    folder, bridge_dir = path.parent, path.parent.parent
    if os.path.lexists(folder) and (is_link_or_reparse(folder) or not folder.is_dir()):
        move_aside(folder, bridge_dir)
    if os.path.lexists(path):
        if is_link_or_reparse(path) or path.is_dir():
            move_aside(path, bridge_dir)
        elif path.read_bytes() == content:
            return False
    bridge._ensure_secure_bridge_dir(bridge_dir)
    bridge._ensure_dir(folder)
    new = bridge_dir / f"{path.name}.{secrets.token_hex(8)}"
    try:
        new.write_bytes(content)
        os.replace(new, path)
    finally:
        new.unlink(missing_ok=True)
    return True


def move_aside(path: Path, bridge_dir: Path) -> None:
    """Free the name *path* without following a link or deleting what is there."""
    os.replace(path, bridge_dir / f"replaced-{secrets.token_hex(8)}")


def _deny(reason: str) -> dict[str, Any]:
    return {"permissionDecision": "deny", "permissionDecisionReason": reason}


def _json_object(response: httpx.Response) -> dict[str, Any] | None:
    with contextlib.suppress(ValueError):
        content = response.json()
        if isinstance(content, dict):
            return content
    return None


def _question_digest(tool: str, arguments: dict[str, Any]) -> str:
    """Identify a call by what Copilot's question shows of it: of a shell call, the command."""
    if tool.lower() in _SHELL_TOOLS:
        return call_digest("shell", arguments.get("command"))
    return call_digest(tool, arguments)


def _says_remember(verdict: dict[str, Any] | None) -> bool:
    """Whether the person chose "don't ask again" on a card that offered it."""
    decision = ((verdict or {}).get("hookSpecificOutput") or {}).get("decision") or {}
    return decision.get("remember") is True


def _copilot_shape(output: dict[str, object] | None) -> dict[str, Any]:
    """Take Copilot's flat answer out of the Claude-shaped *output*."""
    specific = output.get("hookSpecificOutput") if output else None
    if not isinstance(specific, dict):
        return {}
    answer = {key: value for key, value in specific.items() if key != "hookEventName"}
    if answer.get("permissionDecision") == "deny":
        answer.setdefault("permissionDecisionReason", "Denied by an Omnigent policy.")
    return answer
