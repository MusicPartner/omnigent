"""In Manual a person decides before Copilot runs Omnigent's shell, write and session tools.

Copilot without a terminal shows no card for them: the SDK gets them as approved, and the
server asks only where a policy does. So the server's engine gets one more guard, where upstream
adds the guard of Pi's ``ask`` mode, and a policy that asks about the same call shares its card.
Copilot over ACP shows its own card for every MCP tool, so there is no guard.

In Plan a person decides in every form of Copilot and in every permission mode, see
:func:`asked_in_plan`. Each form asks where it sees the call before it runs.
"""

from __future__ import annotations

import dataclasses
import functools
import json
from collections.abc import Awaitable, Callable, Mapping
from types import ModuleType
from typing import TYPE_CHECKING, Any

from omnigent._fork.copilot_modes import MODE
from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.entities import Conversation
    from omnigent.policies.schema import PolicyEvent, PolicyResponse
    from omnigent.policies.types import PolicyResult
    from omnigent.spec.types import FunctionPolicySpec

# A terminal shows this name; Copilot's own cards without a terminal have it too.
POLICY = "copilot_sdk_permission"
_TERMINAL = frozenset({"sys_terminal_launch", "sys_terminal_send"})
# ``sys_watch_set`` also runs a command; upstream's review of scheduled work asks before it.
# A new session doesn't take the Manual mode, so its own shell may not ask.
ASK_TOOLS = _TERMINAL | {
    "sys_os_shell",
    "sys_os_write",
    "sys_os_edit",
    "sys_agent_download",
    "sys_session_create",
}
# Our tools that write files, run commands, or start or drive a session. The server asks about
# scheduled work, in every mode.
ASKED_IN_PLAN = ASK_TOOLS | {"export_agent", "sys_session_message", "sys_session_send"}
# The argument that a card quotes: the first of these that the call has.
_QUOTED = ("command", "path", "agent_id", "config_path", "dest_filename")
_ASYNC = "sys_call_async"
_START = "GitHub Copilot wants to run "

# Only known reads may run in the background without an SDK Plan card.
PLAN_READS = frozenset(
    {
        "browser_screenshot",
        "browser_snapshot",
        "hindsight_recall",
        "hindsight_reflect",
        "list_comments",
        "load_skill",
        "memory_get",
        "memory_list",
        "memory_search",
        "nimble_extract",
        "nimble_research",
        "read_skill_file",
        "search_conversations",
        "sys_advise_models",
        "sys_agent_get",
        "sys_agent_list",
        "sys_files_download",
        "sys_files_list",
        "sys_journal_read",
        "sys_list_models",
        "sys_os_read",
        "sys_policy_registry",
        "sys_project_list",
        "sys_scheduled_task_list",
        "sys_session_get_history",
        "sys_session_get_info",
        "sys_session_list",
        "sys_space_action_list",
        "sys_space_comment_list",
        "sys_space_describe",
        "sys_space_get",
        "sys_space_list",
        "sys_space_revision_get",
        "sys_terminal_list",
        "sys_terminal_read",
        "sys_user_inbox_list",
        "sys_workflow_list",
        "sys_workflow_load",
        "web_fetch",
        "web_read",
        "web_search",
    }
)


def started_tool(tool: str, arguments: Mapping[str, Any]) -> str:
    """The tool of ours that a call runs: for ``sys_call_async`` the one it starts."""
    return str(arguments.get("tool")) if tool == _ASYNC else tool


def asked_in_plan(tool: str, arguments: Mapping[str, Any]) -> bool:
    """Whether a person decides about this call of our *tool* while Copilot is in Plan."""
    return started_tool(tool, arguments) in ASKED_IN_PLAN


def asked_in_sdk_plan(tool: str, arguments: Mapping[str, Any]) -> bool:
    """The SDK also preapproves agent-defined tools, whose effects are unknown."""
    if tool == _ASYNC:
        return started_tool(tool, arguments) not in PLAN_READS
    return tool == "sys_session_update" or tool in ASKED_IN_PLAN


def ask_before_own_tools(event: PolicyEvent) -> PolicyResponse:
    """ASK before one of :data:`ASK_TOOLS` runs, also in the background."""
    from omnigent.policies.builtins.safety import (
        _ask_preview_text,
        _pi_guarded_call,
        _terminal_call_preview,
    )

    if event.get("type") != "tool_call":
        return {"result": "ALLOW"}
    tool, args = _pi_guarded_call(event)
    if tool == _ASYNC:
        tool, args = str(args.get("tool")), _inner_arguments(args.get("args"))
    if tool not in ASK_TOOLS:
        return {"result": "ALLOW"}
    if tool in _TERMINAL:
        preview = _terminal_call_preview(tool, args)
    else:
        preview = _ask_preview_text(next(filter(None, map(args.get, _QUOTED)), ""))
    # An unwatched run gives the agent this text as the refusal, so it is no question.
    return {
        "result": "ASK",
        "reason": f"{_START}{tool}({preview!r}). Manual mode needs your approval.",
    }


def _inner_arguments(text: object) -> dict[str, Any]:
    """The arguments ``sys_call_async`` passes on; the card has an empty preview without them."""
    try:
        args = json.loads(text) if isinstance(text, str) else text
    except ValueError:
        return {}
    return args if isinstance(args, dict) else {}


def _is_manual(session: Conversation) -> bool:
    """Whether *session* asks a person, or without a chosen mode a session above it does."""
    from omnigent.runtime import get_conversation_store

    current: Conversation | None = session
    seen: set[str] = set()
    while current is not None and current.id not in seen:
        # The session itself runs Copilot, also when its file names no program.
        if _asks(current, "copilot" if current is session else None):
            return True
        if MODE in current.labels or current.parent_conversation_id is None:
            return False
        seen.add(current.id)
        current = get_conversation_store().get_conversation(current.parent_conversation_id)
    return False


def _asks(session: Conversation, unnamed: str | None) -> bool:
    """Whether the chosen mode asks, or without one the mode in the session's agent file.

    The file of another program, such as Claude Code, names a mode of that program.

    :param unnamed: What runs a file that names no program, if known.
    """
    from omnigent._fork.copilot_started_modes import FREEDOM, NO_SPEC_MODE, copilot_form
    from omnigent.runtime import get_agent_cache, get_agent_store
    from omnigent.runtime.policies.builder import _resolve_sub_agent_spec

    if MODE in session.labels:
        return session.labels[MODE] == "manual"
    agent = get_agent_store().get(session.agent_id) if session.agent_id else None
    if agent is None:
        return False
    spec = get_agent_cache().load_spec(
        agent.id, agent.bundle_location, expand_env=agent.operator_authored
    )
    config = (_resolve_sub_agent_spec(spec, session) or spec).executor.config
    program = config.get("harness") or unnamed
    if copilot_form(program, program) is None:
        return False
    own = config.get("permission_mode")
    return own not in NO_SPEC_MODE and str(own) not in FREEDOM


def _with_guard(
    original: Callable[..., tuple[FunctionPolicySpec, ...]], _module: ModuleType
) -> Callable[..., tuple[FunctionPolicySpec, ...]]:
    from omnigent.spec.types import FunctionPolicySpec, FunctionRef, Phase, PhaseSelector

    guard = FunctionPolicySpec(
        name=POLICY,
        on=[PhaseSelector(Phase.TOOL_CALL)],
        function=FunctionRef(path=f"{__name__}.{ask_before_own_tools.__name__}", arguments=None),
    )

    @functools.wraps(original)
    def required(
        conversation: Conversation | None, harness: str | None, *, native_tool_hook: bool = False
    ) -> tuple[FunctionPolicySpec, ...]:
        from omnigent.harness_entries import HarnessEntry, harness_entry

        specs = original(conversation, harness, native_tool_hook=native_tool_hook)
        # The hook's route also judges the tool that an approved ``sys_call_async`` starts.
        if (
            conversation is None
            or native_tool_hook
            or harness_entry(harness) != HarnessEntry("copilot", "headless")
            or not _is_manual(conversation)
        ):
            return specs
        return (*specs, guard)

    return required


def _without_the_name(
    original: Callable[..., Awaitable[PolicyResult]], _module: ModuleType
) -> Callable[..., Awaitable[PolicyResult]]:
    """Leave this guard's name out of the text, where the engine puts each policy's name first.

    A person reads the text on the card, or in the chat when nobody watches, and set no policy.
    """

    @functools.wraps(original)
    async def evaluate(*args: Any, **kwargs: Any) -> PolicyResult:
        result = await original(*args, **kwargs)
        if POLICY not in (result.deciding_policies or ()):
            return result
        reason = str(result.reason).replace(f"{POLICY}: {_START}", _START)
        return dataclasses.replace(result, reason=reason)

    return evaluate


register(
    Patch(
        "omnigent.runtime.policies.engine",
        "PolicyEngine._evaluate_composed",
        _without_the_name,
        "6a78f22bea5d316a",
        "the card of Copilot's Manual mode has no internal name",
    )
)
register(
    Patch(
        "omnigent.runtime.policies.builder",
        "_required_approval_specs",
        _with_guard,
        "9b0d2b44d11fa4f8",
        "in Manual, Copilot without a terminal asks before our shell, write and session tools",
    )
)
