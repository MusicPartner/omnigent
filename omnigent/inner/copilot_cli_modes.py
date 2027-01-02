"""Permission and execution modes of a Copilot CLI (ACP) session.

A mode is selected when the ACP session starts and read back from the CLI, and a turn may
not change it. Every session runs behind the gate of :mod:`omnigent.inner.acp_assisted`, for
the policy plugin's prompt hook. Any mode but manual in agent mode also needs every tool call
to reach Omnigent's policies, so such a session sends the gate each of them.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import re
import shutil
import subprocess
from collections.abc import AsyncGenerator, Callable
from typing import Any

from omnigent._fork.copilot_acp_plan import PlanProposal, review, submit
from omnigent._fork.copilot_manual_tools import asked_in_plan
from omnigent._fork.copilot_mode_report import shown_mode, with_mode_reports
from omnigent._fork.copilot_modes import (
    PLAN_DECLINED,
    applicable_permission,
    enrolled,
    execution_mode,
    mode_refusal,
    plan_feedback,
    starts_with_mode_command,
    starts_with_slash,
)
from omnigent.inner import acp_assisted
from omnigent.inner.acp_copilot_policy_hook import (
    HookUnavailableError,
    policy_turn,
    requested_plan,
    require_gate,
    reviews_first,
)
from omnigent.inner.copilot_cli_agent import is_copilot_command, keep_copilot_home
from omnigent.inner.executor import ExecutorError, ExecutorEvent, TurnComplete
from omnigent.runtime.launch_contributions import LaunchContribution, LaunchRequest

logger = logging.getLogger(__name__)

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


def check_program(executor: Any) -> None:
    """Refuse a Copilot below the minimum: the host does not see one that an agent file names."""
    from omnigent.harness_versions import STATUS_OK, classify_harness_version
    from omnigent.onboarding.fork_copilot_install import other_version_refusal
    from omnigent.onboarding.fork_harness_minimums import COPILOT_MIN_VERSION
    from omnigent.onboarding.fork_harness_state import (
        COPILOT_CLI_KEY,
        outdated_sentence,
        reported_version,
        slow_sentence,
    )
    from omnigent.onboarding.harness_install import READINESS_CLI_PROBE_TIMEOUT_S

    program, *args = executor._argv
    if reason := other_version_refusal(args):
        raise HookUnavailableError(reason)
    if shutil.which(program) is None:
        raise HookUnavailableError(
            f"GitHub Copilot was not found: the agent's command names {program}. Correct the "
            "command or install GitHub Copilot on that machine."
        )
    # As the start builds it, without what the launch adds: that holds keys, and no version.
    env = inspect.unwrap(type(executor)._build_spawn_env)(executor)
    keep_copilot_home(env)
    try:
        version = reported_version(program, env, READINESS_CLI_PROBE_TIMEOUT_S)
    except subprocess.TimeoutExpired as slow:
        raise HookUnavailableError(slow_sentence(COPILOT_CLI_KEY, program, slow.timeout)) from None
    status = classify_harness_version(
        binary_present=True, installed=version, minimum=COPILOT_MIN_VERSION, latest=None
    )
    if status != STATUS_OK:
        raise HookUnavailableError(outdated_sentence(COPILOT_CLI_KEY, program, version))


def spawn_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """Ask for the gate when the mode needs it, and drop the CLI's own blanket approvals."""
    if request.harness != "acp":
        return None
    require_gate(request.executor, gated(request.executor))
    if not selected(request.executor):
        return None
    return LaunchContribution(
        env_unset=frozenset({"COPILOT_ALLOW_ALL", "COPILOT_ASSISTED_APPROVAL"})
    )


def wrap_start(original: Callable) -> Callable:
    @functools.wraps(original)
    async def start(self: Any) -> None:
        from omnigent.onboarding.fork_harness_state import fetched_sentence

        if selected(self) is not None:
            if any(
                arg.startswith(("--allow-all", "--yolo", "--allow-tool", "--assisted-approval"))
                for arg in self._argv[1:]
            ):
                raise HookUnavailableError(
                    "Copilot ACP was not started: its command already sets a permission mode. "
                    "Remove that option from the agent's command."
                )
        if not is_copilot_command(self._config.command):
            return await original(self)
        if reason := fetched_sentence(self._config.command):
            raise HookUnavailableError(reason)
        if not getattr(self, "only_lists_models", False):
            await asyncio.to_thread(check_program, self)
        # For every Copilot CLI: the policy plugin's prompt hook posts to the gate.
        return await acp_assisted.start_behind_gate(
            self, original, functools.partial(_plan_question, self)
        )

    return start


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
        if method == "session/new":
            self._copilot_bars_autopilot = False
            self._copilot_last_mode = None
        reply = await original(self, method, params, *args, **kwargs)
        if method != "session/new" or "error" in reply or not (mode := applied(self)):
            return reply
        result = reply["result"]
        await _require_confirmed(
            self, original, result["sessionId"], mode, f"/permissions {_SLASH_ARGUMENT[mode]}"
        )
        if execution := _execution(self):
            await _set_execution(self, original, result, mode, execution)
            self._copilot_bars_autopilot = execution != "autopilot"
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


class UnexpectedMode(HookUnavailableError):
    """The CLI reported an execution mode that nobody approved."""


def _bar_autopilot(executor: Any) -> None:
    """Bar autopilot again at a prompt, unless the session moved on to it.

    A plan exit that offers nothing else lifts the bar, also when the person rejects it.
    """
    if execution_mode() not in (None, "autopilot") and (
        getattr(executor, "_copilot_last_mode", None) != f"{_ACP_MODE_PREFIX}autopilot"
    ):
        executor._copilot_bars_autopilot = True


def _refuse_autopilot(executor: Any) -> None:
    """Stop when the CLI last reported autopilot and nobody chose it."""
    if getattr(executor, "_copilot_bars_autopilot", False) and (
        getattr(executor, "_copilot_mode_value", None) == f"{_ACP_MODE_PREFIX}autopilot"
    ):
        raise UnexpectedMode("Copilot ACP reported the autopilot mode.")


def wrap_send(original: Callable) -> Callable:
    """Refuse a Copilot prompt, system prompt included, that starts with a mode command."""

    @functools.wraps(original)
    async def send(self: Any, msg: dict) -> None:
        if (
            msg.get("method") == "session/prompt"
            and not getattr(self, "_copilot_internal_prompt", False)
            and is_copilot_command(self._config.command)
        ):
            continuation = getattr(self, "_copilot_plan_continuation", None)
            if continuation and (
                self._session_id != continuation.session
                or getattr(self, "_copilot_stopped_prompt", None) == continuation.prompt
            ):
                raise UnexpectedMode("The approved Plan turn is no longer active.")
            blocks = (msg.get("params") or {}).get("prompt") or []
            first = blocks[0] if blocks and isinstance(blocks[0], dict) else {}
            # The prompt starts with the system prompt on a new session, else the user's text.
            text = first.get("text") or ""
            if starts_with_mode_command(text):
                raise ModeCommandRefused(mode_refusal(text))
            # A report between turns can be noted where its refusal is only logged.
            _refuse_autopilot(self)
            _bar_autopilot(self)
            self._copilot_slash_turn = starts_with_slash(text)
            # Only a report made after this command shows where the CLI is now.
            self._copilot_mode_value = None
        await original(self, msg)

    return send


async def _call_rpc(executor: Any, method: str, params: dict) -> dict:
    return await executor._rpc(method, params)


def note_mode(executor: Any, options: list) -> None:
    """Keep the execution mode the CLI last reported, and stop at one nobody chose."""
    for option in options:
        if isinstance(option, dict) and option.get("id") == "mode":
            value = option.get("currentValue")
            plan = f"{_ACP_MODE_PREFIX}plan"
            last = getattr(executor, "_copilot_last_mode", None)
            if last == plan and value != plan:
                if value == f"{_ACP_MODE_PREFIX}agent" and getattr(
                    executor, "_copilot_plan_commit", False
                ):
                    # An update can precede the RPC replies. It is not a commit.
                    continue
                raise UnexpectedMode("Copilot ACP left Plan without plan approval.")
            if value == plan:
                executor._copilot_plan_left = False
            executor._copilot_mode_value = value
            executor._copilot_last_mode = value
    _refuse_autopilot(executor)


def _left_plan(executor: Any) -> bool:
    """Whether the plan that the chat was started in is approved."""
    return execution_mode() == "plan" and getattr(executor, "_copilot_plan_left", False)


def _execution(executor: Any) -> str | None:
    """The execution mode for the session: the chosen one, or agent mode behind the plan."""
    return "agent" if _left_plan(executor) else execution_mode()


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
    if execution := _execution(executor):
        await _require_execution(executor, execution)


def _current_execution(executor: Any) -> str:
    """The execution mode the CLI is in: its last report, else the one it started in, if any."""
    last = str(getattr(executor, "_copilot_last_mode", None) or "")
    return last.removeprefix(_ACP_MODE_PREFIX) or _execution(executor) or ""


def in_plan(executor: Any, *, starting: bool = False) -> bool:
    return (_execution(executor) if starting else _current_execution(executor)) == "plan"


def _plan_question(executor: Any, tool: str, arguments: dict[str, Any]) -> str | None:
    """What a refusal says when a person decides about this call of our *tool*, because of Plan."""
    if _current_execution(executor) == "plan" and asked_in_plan(tool, arguments):
        return PLAN_DECLINED
    return None


def _shown_mode(executor: Any) -> str | None:
    """The mode to show for an enrolled session: the CLI's last report, else as it started."""
    permission = applied(executor)
    if permission is None or _execution(executor) is None:
        return None
    return shown_mode(permission, _current_execution(executor))


async def _approve_plan(executor: Any, proposal: PlanProposal, permission: str) -> None:
    value = f"{_ACP_MODE_PREFIX}agent"
    executor._copilot_plan_commit = True
    try:
        options = await _select_mode(executor, _call_rpc, proposal.session, value)
        if not proposal.is_current(executor):
            raise HookUnavailableError(
                "The approved Plan turn ended before its mode was confirmed."
            )
        if not any(o.get("id") == "mode" and o.get("currentValue") == value for o in options):
            raise HookUnavailableError(
                "Copilot ACP did not confirm Agent mode after Plan approval."
            )
        await _require_confirmed(executor, _call_rpc, proposal.session, permission)
        if not proposal.is_current(executor):
            raise HookUnavailableError(
                "The approved Plan turn ended before its permissions were confirmed."
            )
        executor._copilot_last_mode = executor._copilot_mode_value = value
        executor._copilot_plan_left = True
    except asyncio.CancelledError:
        await executor.close()
        raise
    finally:
        executor._copilot_plan_commit = False


def wrap_run_turn(
    original: Callable[..., AsyncGenerator[ExecutorEvent, None]],
) -> Callable[..., AsyncGenerator[ExecutorEvent, None]]:
    """Refuse or stop a Copilot turn that changes the modes; check them after a slash command."""

    async def steps(self: Any, messages: list, *args: Any, **kwargs: Any):
        from contextlib import aclosing

        self._copilot_plan_proposal = None
        turn_messages = messages
        try:
            while True:
                self._copilot_slash_turn = False
                async with aclosing(original(self, turn_messages, *args, **kwargs)) as turn:
                    async for event in turn:
                        if isinstance(event, TurnComplete):
                            if self._copilot_slash_turn:
                                await _require_unchanged(self)
                            proposal = self._copilot_plan_proposal
                            if proposal and (permission := applied(self)) is not None:
                                answer = await review(self, proposal)
                                followup = None
                                if answer is not None and answer.action == "accept":
                                    await _approve_plan(self, proposal, permission)
                                    followup = (
                                        "The user approved the Plan card. "
                                        "Implement the approved plan."
                                    )
                                elif answer is not None and answer.action == "decline":
                                    followup = plan_feedback(answer.content)
                                self._copilot_plan_proposal = None
                                if followup is not None:
                                    break
                        yield event
                    else:
                        return
                if not proposal.is_current(self):
                    return
                self._copilot_plan_continuation = proposal
                turn_messages = [*messages, {"role": "user", "content": followup}]
        finally:
            self._copilot_plan_continuation = None
            self._copilot_plan_proposal = None

    @functools.wraps(original)
    async def run_turn(self: Any, messages: list, *args: Any, **kwargs: Any):
        from contextlib import aclosing

        sent_before = self._system_prompt_sent
        try:
            async with aclosing(
                with_mode_reports(
                    steps(self, messages, *args, **kwargs),
                    lambda: _shown_mode(self),
                    lambda: _left_plan(self),
                )
            ) as turn:
                async for event in turn:
                    yield event
        except (HookUnavailableError, TimeoutError) as exc:
            slash = self._copilot_slash_turn and not isinstance(exc, UnexpectedMode)
            await self.close()
            label = (
                "A slash command changed the modes" if slash else "Copilot ACP changed the modes"
            )
            yield ExecutorError(message=f"{label}: {exc}")
        except ModeCommandRefused as exc:
            self._system_prompt_sent = sent_before
            self._pending.pop(self._active_prompt_request_id, None)
            self._active_prompt_request_id = None
            yield ExecutorError(message=str(exc))

    return run_turn


def _drop_autopilot(executor: Any, params: dict) -> None:
    """Offer autopilot only with the policy hook and only when nothing else lets the call go on.

    The pick is by kind first, so an autopilot option left in the list could win over an
    interactive option of another kind.
    """
    options = [o for o in params.get("options") or [] if isinstance(o, dict)]

    def autopilot(option: dict) -> bool:
        return "autopilot" in f"{option.get('optionId')} {option.get('name')}".lower()

    if reviews_first(executor):
        # Copilot handed this one call to a person, not a lasting permission change.
        params["options"] = [
            o
            for o in options
            if o.get("kind") in ("allow_once", "reject_once")
            and o.get("optionId")
            and not autopilot(o)
        ]
        return
    other_way = any("allow" in str(o.get("kind")) and not autopilot(o) for o in options)
    keep = gated(executor) and _current_execution(executor) != "plan" and not other_way
    if keep and any(map(autopilot, options)):
        # Autopilot is the only way on from here, so the answer may choose it.
        executor._copilot_bars_autopilot = False
    if "options" in params:
        params["options"] = [o for o in options if keep or not autopilot(o)]


def wrap_response(original: Callable) -> Callable:
    @functools.wraps(original)
    async def respond(self: Any, request: dict) -> None:
        if is_copilot_command(self._config.command):
            if policy_turn(self) is None:
                reply = {"jsonrpc": "2.0", "id": request.get("id")}
                if request.get("method") == "session/request_permission":
                    reply["result"] = acp_assisted.reject_once(self, request.get("params") or {})
                else:
                    reply["error"] = {"code": -32800, "message": "Turn cancelled"}
                await self._send(reply)
                return
            if request.get("method") == "session/request_permission":
                params = request.get("params") or {}
                if (
                    _current_execution(self) == "plan"
                    and (params.get("toolCall") or {}).get("kind") == "switch_mode"
                ):
                    if params.get("sessionId") == self._session_id:
                        submit(self, requested_plan(self, params))
                    await self._send(
                        {
                            "jsonrpc": "2.0",
                            "id": request.get("id"),
                            "result": acp_assisted.reject_once(self, params),
                        }
                    )
                    return
                _drop_autopilot(self, params)
        await original(self, request)

    return respond
