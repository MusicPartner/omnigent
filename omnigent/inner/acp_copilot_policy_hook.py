"""Send every Copilot CLI (ACP) tool call to Omnigent's TOOL_CALL policies.

The Copilot CLI asks permission only for calls it does not treat as safe, so a
read-only command or a file read never reaches ``session/request_permission`` and
policies such as ``max_tool_calls_per_session`` miss it. ACP has no pre-tool hook, but one of
the CLI's ``preToolUse`` hooks sends the call to the session's gate (see
:mod:`omnigent.inner.acp_assisted`). A session gets such a hook when the server enabled
``acp_policy.all_tools`` (see :mod:`omnigent.inner.acp_policy_server_setting`).

The hook is a plugin in a private folder of this process, named with ``--plugin-dir``.
Plugin hooks run after the user's and the repository's, so policies see a command as those
hooks left it, and a repository's ``allow`` cannot override this ``deny``. A
launch that needs the plugin but cannot write it is refused. Its name is different in each
launch, because the CLI loads only one of two plugins with the same name.

The hook answers ``deny`` or nothing. The CLI takes an ``allow``, and a yes to an ``ask``, as
the last word: it then skips the rules by which a person forbids it a tool. So the gate notes
a person's yes, the CLI applies its rules, and the note answers the requests that may follow.

A session also gets the plugin, whatever the setting, where hooks of the repository or of the
person's Copilot folder could approve a call before a person is asked.

A gated session (see :mod:`omnigent.inner.copilot_cli_modes`) always has the plugin: policy
ALLOW leaves the decision to Copilot, DENY blocks before review. In a repository whose own
hooks could then approve the call, every such session but allow-all asks a person, as in
manual mode.

Where a person is asked about each call, the gate decides it like a permission request with the
hook's reason in its title (``"view: <reason>"``); the wrappers below strip it so policies see
the plain tool name. Only the CLI's own read-only tools, which it never asks about by itself,
are approved without a card when policies allow them; MCP tools, fetches and unknown tools
keep their card.

The agent's own shell can delete or edit the plugin mid-session, after which the CLI runs
read-only tools without asking. The plugin is checked at turn start, at each permission
request and at each tool call; a missing or changed file denies the request and ends the
turn with an error, which drops the process so the next turn respawns it with a new plugin.

A repository's settings can switch the hook off, and its agent files can bring hooks that
run after it. A session that relies on it is refused there, at launch and with the same checks
as the plugin (see :mod:`omnigent.inner.copilot_hook_switch`).

An organization can also allow only its own hooks, which skips this plugin without a sign. So
its prompt hook, which the CLI waits for before it asks the model, is a request to the session's
gate. The CLI runs some tools without waiting for us, so its recording is watched during a turn:
a turn there, or a tool call, before that hook ends the CLI, and no request is approved.
Such a setting that arrives in a running session after a hook has run is not noticed.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from typing import Any

from omnigent.inner import _proc
from omnigent.inner import acp_policy_server_setting as server_setting
from omnigent.inner.copilot_cli_agent import drives_copilot_cli as drives_copilot_cli
from omnigent.inner.copilot_cli_agent import is_copilot_command, keep_copilot_home
from omnigent.inner.copilot_hook_switch import (
    ALLOW_LOOPBACK_HOOKS_ENV,
    HOOK_NOT_RUN,
    all_hooks_are_off,
    hook_switch_file,
    hook_switch_reason,
    repository_hooks_may_answer,
)
from omnigent.inner.copilot_own_tools import note_spawn_env, own_tool
from omnigent.inner.copilot_tool_hook import NEVER_ASKED, hook_policy_input
from omnigent.inner.datamodel import OSEnvSandboxSpec, OSEnvSpec
from omnigent.inner.executor import (
    ExecutorError,
    ExecutorEvent,
    ReasoningChunk,
    ToolCallComplete,
    ToolCallRequest,
)
from omnigent.inner.tool_event_wrappers import (
    CHANGING_KINDS,
    POLICY_REFUSAL,
    ask_person,
    decide_permission,
    permission_event,
)
from omnigent.inner.unwatched_answer import UNANSWERED
from omnigent.native.native_policy_hook import decode_json_object_arguments
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchRequest,
    env_replacement,
)
from omnigent.runtime.tool_events import PolicyToolCall, ToolCallEvent, tool_event_port

logger = logging.getLogger(__name__)

# Not the names the shared hook file of older releases reads, so that file stays silent here.
ASK_ALL_ENV = "OMNIGENT_ACP_POLICY_ASK"
GATE_PORT_ENV = "OMNIGENT_ACP_POLICY_GATE_PORT"
# Executor attribute: the folder of the plugin its last spawn relies on, or None.
_PLUGIN_ATTR = "_omnigent_policy_plugin"
# Executor attribute: whether that spawn sends every call to its gate.
_GATED_ATTR = "_omnigent_policy_gated"
# Executor attribute: whether that spawn's prompt hook has yet to run.
_UNPROVEN_ATTR = "_omnigent_policy_unproven"
# The files of each plugin this process wrote, by its folder.
_written: dict[Path, dict[str, str]] = {}
# How often the recording is looked at until then: a tool takes longer than a second to start.
_PROOF_S = 0.1
# Executor attribute: whether that spawn's gate asks a person about each call.
_ASKS_PERSON_ATTR = "_omnigent_policy_asks_person"
# Executor attribute: by id, the call arguments and accepted paths (None: whole call).
_ACCEPTED_ATTR = "_omnigent_accepted_calls"
# Executor attribute: by id, the calls that policies are done with, and Copilot's names for them.
_JUDGED_ATTR = "_omnigent_judged_calls"
# What the CLI's request adds to a call's arguments: it repeats the call for a person to read.
# The path of a call outside the workspace is one that its command or arguments already have.
_SHOWN_TO_A_PERSON = frozenset({"change", "fileEdits", "intention", "path"})
# The id of such a call while the gate itself asks a person about it.
_JUDGED_ID: ContextVar[str | None] = ContextVar("copilot_judged_id", default=None)
# Copilot asks nothing about a call that it allows or refuses by itself, so its note stays.
_MOST_ACCEPTED = 64
HOOK_REASON = "omnigent policy check"
_TITLE_SUFFIX = f": {HOOK_REASON}"
# A card waits as long as in Claude Code and Codex. A hook that times out blocks nothing.
_HOOK_WAIT_SECONDS = 86_400
# The gate answers deny this long before the CLI gives up on the hook.
GATE_REVIEW_SECONDS = _HOOK_WAIT_SECONDS - 60
# The CLI's built-in tools it runs without asking; a policy ALLOW approves them without a card.
# Anything else (MCP tools of any kind, web fetches, unknown tools) still asks the user.
_READ_ONLY_KINDS = frozenset({"read", "search", "think"})
_BUILTIN_READ_ONLY_TOOLS = frozenset({"view", "glob", "grep", "think", "report_intent"})
# The kind that the CLI gives a call of its own tools in a permission request; else "other".
_KINDS = {
    **dict.fromkeys(("bash", "powershell", "shell"), "execute"),
    **dict.fromkeys(("edit", "create", "apply_patch"), "edit"),
    **dict.fromkeys(("glob", "grep"), "search"),
    **dict.fromkeys(("think", "report_intent"), "think"),
    "view": "read",
    "web_fetch": "fetch",
}

_Params = dict[str, Any]  # type: ignore[explicit-any]
_Decision = tuple[bool, str | None]

_DENY = json.dumps(
    {
        "permissionDecision": "deny",
        "permissionDecisionReason": "GitHub Copilot policy gate unavailable",
    }
)
# Forwards the call to the gate. A session that relies on the hook always has one.
_HOOK = {
    "type": "command",
    "powershell": (
        f"if ($env:{GATE_PORT_ENV}) {{ $ErrorActionPreference = 'Stop'; "
        "$OutputEncoding = [Console]::InputEncoding = [Text.UTF8Encoding]::new($false); "
        "[Console]::In.ReadToEnd() | "
        "& $env:OMNIGENT_ACP_PYTHON -I -X utf8 $env:OMNIGENT_ACP_HOOK; exit $LASTEXITCODE } "
        f"if ($env:{ASK_ALL_ENV} -eq '1') {{ [Console]::In.ReadToEnd() | Out-Null; '{_DENY}' }}"
    ),
    "bash": (
        f'if [ -n "${GATE_PORT_ENV}" ]; then exec "$OMNIGENT_ACP_PYTHON" '
        '-I -X utf8 "$OMNIGENT_ACP_HOOK"; fi; '
        f"cat >/dev/null; if [ \"${ASK_ALL_ENV}\" = 1 ]; then printf '%s' '{_DENY}'; fi"
    ),
}


class HookUnavailableError(RuntimeError):
    """Every Copilot CLI tool call must reach policies, but the hook is not in place."""


def opted_in(environ: Mapping[str, str] | None = None) -> bool:
    """Whether the server sends every tool call to policies."""
    return server_setting.stamped_value(environ) is True


def _plugin_files(folder: Path, prompt_hook: _Params | None = None) -> dict[str, str]:
    """The content of the plugin in *folder*, named after that folder's random name."""
    # The CLI accepts letters, digits, hyphens and dots.
    name = folder.name.replace("_", "0")
    manifest = {"name": name, "version": "1.0.0", "hooks": "hooks.json"}
    hooks = {"preToolUse": [{**_HOOK, "timeoutSec": _HOOK_WAIT_SECONDS}]}
    if prompt_hook:
        # The gate tells a call that ended from a prompt by the request's body.
        for event in ("userPromptSubmitted", "postToolUse", "postToolUseFailure"):
            hooks[event] = [prompt_hook]
    return {
        "plugin.json": json.dumps(manifest),
        "hooks.json": json.dumps({"version": 1, "hooks": hooks}, indent=2),
    }


def _write_plugin(prompt_hook: _Params | None = None) -> tempfile.TemporaryDirectory[str]:
    try:
        plugin = tempfile.TemporaryDirectory(
            prefix="omnigent-copilot-policy-", ignore_cleanup_errors=True
        )
        files = _plugin_files(Path(plugin.name), prompt_hook)
        _written[Path(plugin.name)] = files
        for name, content in files.items():
            Path(plugin.name, name).write_text(content, encoding="utf-8")
    except OSError as exc:
        raise HookUnavailableError(
            "Copilot ACP was not started: Omnigent could not write the file that lets policies "
            f"check its tool calls ({exc}). Make the temporary folder writable, then send your "
            "message again."
        ) from exc
    return plugin


def drop_plugin(executor: Any) -> None:
    """Delete the plugin of *executor*'s last spawn."""
    plugin = getattr(executor, _PLUGIN_ATTR, None)
    setattr(executor, _PLUGIN_ATTR, None)
    setattr(executor, _UNPROVEN_ATTR, False)
    setattr(executor, _ACCEPTED_ATTR, {})
    setattr(executor, _JUDGED_ATTR, {})
    if plugin is not None:
        _written.pop(Path(plugin.name), None)
        plugin.cleanup()


_STOPPED = "Copilot ACP was stopped"


def hook_tampering(plugin: Path) -> str | None:
    """Describe how a file of the *plugin* was removed or changed, or ``None`` if intact."""
    for name, expected in (_written.get(plugin) or _plugin_files(plugin)).items():
        path = plugin / name
        try:
            content = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return f"The Copilot ACP policy hook {path} was deleted"
        except (OSError, UnicodeDecodeError) as exc:
            return f"The Copilot ACP policy hook {path} cannot be read ({exc})"
        if content != expected:
            return f"The Copilot ACP policy hook {path} was changed"
    return None


def _tampering_error() -> ExecutorError:
    return ExecutorError(
        message=(
            "A file that policies need to check Copilot ACP was changed or deleted during the "
            "session. Send your message again."
        ),
        title=_STOPPED,
    )


def _switched_off(workspace: str, gated: bool) -> str | None:
    """Why a session in *workspace* cannot rely on the hook, or ``None`` if it can.

    :param gated: Whether the permission or execution mode needs the hook, whatever the setting.
    """
    path = hook_switch_file(Path(workspace))
    if path is None:
        return None
    way_out = ""
    if gated:
        way_out = (
            ", or start a session with the permission mode Manual and the execution mode Agent"
        )
    elif opted_in(os.environ):
        way_out = ', or turn off the server setting "Check all Copilot ACP tool calls"'
    return f"{hook_switch_reason(path)}{way_out}."


def strip_hook_reason(params: _Params) -> tuple[_Params, bool]:
    """Remove the hook's reason from a permission request's title.

    :returns: ``(params, from_hook)``; *params* is a copy when the title changed.
    """
    request = params.get("toolCall")
    if not isinstance(request, dict):
        return params, False
    title = request.get("title")
    if not isinstance(title, str) or not title.endswith(_TITLE_SUFFIX):
        return params, False
    plain = title[: -len(_TITLE_SUFFIX)] or str(request.get("kind") or "tool")
    return {**params, "toolCall": {**request, "title": plain}}, True


def require_gate(executor: Any, required: bool) -> None:
    """Whether *executor*'s next spawn sends every call to its gate, which may wait for a card."""
    setattr(executor, _GATED_ATTR, required)


def policy_turn(executor: Any) -> int | None:
    """The prompt owning a decision, zero during setup, or None while stopped."""
    prompt = getattr(executor, "_active_prompt_request_id", None) or 0
    return None if prompt == getattr(executor, "_copilot_stopped_prompt", None) else prompt


def stop_turn(executor: Any) -> None:
    executor._copilot_stopped_prompt = executor._active_prompt_request_id or 0
    setattr(executor, _ACCEPTED_ATTR, {})
    setattr(executor, _JUDGED_ATTR, {})


def asks_person(executor: Any) -> bool:
    """Whether the gate asks a person about each call that policies allow."""
    return getattr(executor, _ASKS_PERSON_ATTR, False)


def reviews_first(executor: Any) -> bool:
    """Whether a Copilot session lets its own reviewer decide before asking a person."""
    return executor._config.permission_mode == "assisted" and not asks_person(executor)


def _as_requested(tool: str, raw: object, title: str) -> _Params:
    """A call of the hook as the CLI's request shows one, without the id: it is not that yet."""
    return {
        "title": title,
        "kind": _KINDS.get(tool.lower(), "other"),
        "rawInput": decode_json_object_arguments(raw) or {},
    }


def gate_call(executor: Any, tool: str, raw: object) -> PolicyToolCall:
    """A call of the hook with the name and arguments that its permission request gives it.

    So one rule holds for both, as for the ACP agents that have no hook.
    """
    request = {"toolCall": _as_requested(tool, raw, tool)}
    event = _copilot_call(executor, request, titled_by_hook=True)
    if event is None:
        # A request about it would be refused; here the policies still see what there is.
        return PolicyToolCall(*hook_policy_input(tool, raw))
    return tool_event_port(executor).policy_call(event)


async def ask_about(
    executor: Any, tool: str, raw: object, *, judged_id: object = None
) -> tuple[bool, str | None]:
    """Decide a call as the permission request that an ``ask`` of the hook would bring.

    :param judged_id: The id of a call for :func:`note_judged`; only a person is asked then.
    :returns: Whether the call is accepted, and why it is refused, if it is.
    """
    POLICY_REFUSAL.set(None)
    UNANSWERED.set(None)
    request = {
        "toolCall": _as_requested(tool, raw, f"{tool}{_TITLE_SUFFIX}"),
        "options": [
            {"kind": "allow_once", "optionId": "yes", "name": "Allow"},
            {"kind": "reject_once", "optionId": "no", "name": "Deny"},
        ],
    }
    token = _JUDGED_ID.set(judged_id if isinstance(judged_id, str) and judged_id else None)
    try:
        allowed, _ = await executor._decide_permission(request)
    finally:
        _JUDGED_ID.reset(token)
    if allowed:
        return True, None
    refusal = POLICY_REFUSAL.get()
    reason = (refusal and refusal.reason) or UNANSWERED.get() or "Not approved in Omnigent"
    return False, str(reason)


def note_accepted(
    executor: Any,
    call_id: object,
    arguments: Mapping[str, object] | None,
    paths: set[str] | None = None,
) -> None:
    """Remember consent, with an empty path set recording refusal. None arguments forget it."""
    if not isinstance(call_id, str) or not call_id:
        return
    noted = vars(executor).setdefault(_ACCEPTED_ATTR, {})
    noted.pop(call_id, None)
    if arguments is not None:
        noted[call_id] = arguments, paths
        if len(noted) > _MOST_ACCEPTED:
            del noted[next(iter(noted))]


def note_judged(
    executor: Any, call_id: object, tool: str = "", call: PolicyToolCall | None = None
) -> None:
    """Remember a call that needs no second look of the policies, or without *call* forget it.

    They allowed it at the gate, or it is our own tool, which the server judges when it runs.

    :param tool: Copilot's name for the tool.
    :param call: The call as the policies saw it.
    """
    if not isinstance(call_id, str) or not call_id:
        return
    noted = vars(executor).setdefault(_JUDGED_ATTR, {})
    noted.pop(call_id, None)
    if call is not None:
        noted[call_id] = tool.lower(), call
        if len(noted) > _MOST_ACCEPTED:
            del noted[next(iter(noted))]
        # The port gives this verdict for the id instead of asking the policies.
        evaluated = tool_event_port(executor).evaluated
        evaluated.claim(call_id)
        evaluated.record(call_id, "POLICY_ACTION_ALLOW", "")


def _judged_id(executor: Any, params: _Params, event: ToolCallEvent) -> str | None:
    """The id of the call if *event* shows nothing that the policies have not seen, else ``None``.

    A request that no title of our hook names has only a kind, so the gate saw more than it.
    """
    call_id = (params.get("toolCall") or {}).get("toolCallId")
    noted = getattr(executor, _JUDGED_ATTR, {})
    if not isinstance(call_id, str) or call_id not in noted:
        return None
    tool, judged = noted[call_id]
    asked = tool_event_port(executor).policy_call(event)
    if event.managed_approval:
        if event.vendor_kind == "switch_mode":
            # It shows the plan, and a person answers it.
            return call_id if tool == "exit_plan_mode" else None
        if event.vendor_kind not in ("fetch", "search"):
            return call_id if asked.arguments == judged.arguments else None
        if event.vendor_kind != _KINDS.get(tool):
            return None
    elif asked.name != judged.name:
        return None
    return call_id if _shows_no_more(asked.arguments, judged.arguments) else None


def requested_plan(executor: Any, params: _Params) -> object:
    """Read the plan of an ACP switch correlated with Copilot's own exit tool."""
    request = params.get("toolCall") or {}
    call_id = request.get("toolCallId")
    if request.get("kind") != "switch_mode" or not isinstance(call_id, str):
        return None
    tool, decision = getattr(executor, _JUDGED_ATTR, {}).get(call_id, (None, None))
    if tool != "exit_plan_mode" or decision is None:
        return None
    return decision.arguments.get("planContent") or decision.arguments.get("summary")


def _shows_no_more(asked: dict[str, Any], judged: dict[str, Any]) -> bool:
    """Whether a request names no file, and no other argument, that *judged* does not have."""
    common = asked.keys() & judged.keys()
    if "paths" in common:
        if not set(asked["paths"]) <= set(judged["paths"]):
            return False
        common -= {"path", "paths"}
    return asked.keys() - judged.keys() <= _SHOWN_TO_A_PERSON and all(
        asked[key] == judged[key] for key in common
    )


def _path_list(paths: object) -> list[object]:
    if isinstance(paths, str):
        return [paths]
    return paths if isinstance(paths, list) else []


def _names_path(arguments: Mapping[str, object], path: object) -> bool:
    return isinstance(path, str) and (
        arguments.get("path") == path or path in _path_list(arguments.get("paths"))
    )


def _allow_once(params: _Params) -> bool:
    options = params.get("options") or []
    return sum(isinstance(o, dict) and o.get("kind") == "allow_once" for o in options) == 1


def note_plan_submission(
    executor: Any, turn: int, call_id: str, arguments: Mapping[str, object]
) -> None:
    executor._copilot_plan_permission = (turn, call_id, arguments)


def forget_plan_submission(executor: Any, call_id: object) -> None:
    note = getattr(executor, "_copilot_plan_permission", None)
    if note is not None and note[1] == call_id:
        executor._copilot_plan_permission = None


def _plan_submission_matches(executor: Any, params: _Params) -> bool:
    # The authenticated hook supplies the identity; the request's title is display text.
    call = params.get("toolCall") or {}
    note = getattr(executor, "_copilot_plan_permission", None)
    if note is None or call.get("kind") != "other" or not _allow_once(params):
        return False
    turn, call_id, arguments = note
    return (
        turn == policy_turn(executor)
        and call_id == call.get("toolCallId")
        and call_id not in executor._tool_unresolvable
        and arguments == executor._request_args(params)
    )


def was_accepted(executor: Any, params: _Params) -> bool:
    """Whether the gate's whole-call approval already answers this request."""
    call = params.get("toolCall") or {}
    call_id = call.get("toolCallId")
    noted = getattr(executor, _ACCEPTED_ATTR, {})
    if not isinstance(call_id, str) or call_id not in noted or not _allow_once(params):
        return False
    accepted, paths = noted[call_id]
    if paths is not None or call.get("kind") == "switch_mode":
        return False
    asked = executor._request_args(params)
    # The CLI's own edit request names the file differently, and shows a diff.
    file = asked.get("fileName") if "fileName" not in accepted else None
    if isinstance(file, str):
        name = re.split(r"[\\/]", file)[-1]
        if not any(isinstance(value, str) and name in value for value in accepted.values()):
            return False
    return all(accepted[key] == asked[key] for key in accepted.keys() & asked.keys())


def relies_on_hook(executor: Any, gated: bool) -> bool:
    """Whether a session of *executor* must not run without the hook."""
    return (
        gated
        or opted_in(os.environ)
        # Without policies there is no hook to put behind theirs.
        or (
            getattr(executor, "_policy_evaluator", None) is not None
            and repository_hooks_may_answer(Path(executor._cwd))
            and not all_hooks_are_off(Path(executor._cwd))
        )
    )


def spawn_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """Give a Copilot agent the policy plugin when its tool calls must all reach policies."""
    executor = request.executor
    if request.harness != "acp" or not is_copilot_command(executor._config.command):
        return None
    before = request.env or {}
    env = dict(before)
    keep_copilot_home(env)
    if not getattr(executor, "only_lists_models", False):
        drop_plugin(executor)
        note_spawn_env(executor, None)
        gated = getattr(executor, _GATED_ATTR, False)
        if relies_on_hook(executor, gated):
            added = _rely_on_hook(executor, gated)
            # Ours count: Windows reads a name in any spelling.
            for name in [name for name in env if name.upper() in added]:
                del env[name]
            env.update(added)
            keep_loopback_direct(env)
            note_spawn_env(executor, env)
    return env_replacement(before, env)


def keep_loopback_direct(env: dict[str, str]) -> None:
    """A proxy of *env* must not take the CLI's request to the gate, which is on this machine."""
    if any(env.get(name) for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")):
        listed = env.get("NO_PROXY") or env.get("no_proxy")
        env["NO_PROXY"] = env["no_proxy"] = ",".join(filter(None, (listed, "127.0.0.1")))


def _rely_on_hook(executor: Any, gated: bool) -> dict[str, str]:
    """Write *executor*'s plugin and return the variables its hook reads.

    :raises HookUnavailableError: The evaluator or hook is unavailable, the repository
        switches hooks off, or the sandbox keeps the hook from the gate.
    """
    if getattr(executor, "_policy_evaluator", None) is None:
        raise HookUnavailableError(
            "Copilot ACP was not started: Omnigent's policies can't be reached. "
            "Start the session again."
        )
    refusal = _switched_off(executor._cwd, gated)
    if refusal is not None:
        raise HookUnavailableError(refusal)
    # The launch itself refuses egress rules.
    sandbox = executor._os_env and _sandbox_of(executor._os_env)
    if sandbox and sandbox.type != "none" and not sandbox.allow_network:
        raise HookUnavailableError(
            "Cannot launch Copilot ACP: its sandbox has no network, so it cannot call Omnigent's "
            "policy hook, and its tool calls would skip the policies. Allow the network in "
            "the agent's sandbox."
        )
    # The gate leaves an allowed call undecided, so a repository's hook could approve it.
    asks = not gated or (
        executor._config.permission_mode != "allow-all"
        and repository_hooks_may_answer(Path(executor._cwd))
    )
    setattr(executor, _ASKS_PERSON_ATTR, asks)
    plugin = _write_plugin(executor._copilot_gate.prompt_hook(_HOOK_WAIT_SECONDS))
    setattr(executor, _PLUGIN_ATTR, plugin)
    setattr(executor, _UNPROVEN_ATTR, True)
    return {
        ASK_ALL_ENV: "1",
        ALLOW_LOOPBACK_HOOKS_ENV: "1",
        **executor._copilot_gate.environment(),
        "OMNIGENT_ACP_HOOK": str(Path(__file__).with_name("acp_assisted_hook.py")),
    }


def _sandbox_of(os_env: OSEnvSpec) -> OSEnvSandboxSpec:
    from omnigent.inner.sandbox import _default_sandbox_for_platform

    return os_env.sandbox or _default_sandbox_for_platform()


def _with_read_root(os_env: OSEnvSpec, folder: str) -> OSEnvSpec:
    """*os_env* with *folder* readable in its sandbox, if it has one."""
    sandbox = _sandbox_of(os_env)
    if sandbox.type == "none":
        return os_env
    read_paths = [*(sandbox.read_paths or ()), folder]
    return replace(os_env, sandbox=replace(sandbox, read_paths=read_paths))


def wrap_sandbox_launch(
    original: Callable[..., tuple[str, list[str]]],
) -> Callable[..., tuple[str, list[str]]]:
    """Name the policy plugin in the launch arguments, after any the person configured."""

    @functools.wraps(original)
    def _sandbox_launch(self: Any, spawn_env_names: tuple[str, ...]) -> tuple[str, list[str]]:
        plugin = getattr(self, _PLUGIN_ATTR, None)
        if plugin is None:
            return original(self, spawn_env_names)
        os_env = self._os_env
        try:
            self._os_env = os_env and _with_read_root(os_env, plugin.name)
            launch_path, argv = original(self, spawn_env_names)
        finally:
            self._os_env = os_env
        return launch_path, [*argv, "--plugin-dir", plugin.name]

    return _sandbox_launch


async def lost_hook(executor: Any) -> ExecutorError | None:
    """Why *executor*'s running Copilot CLI can no longer rely on its plugin, if it had one.

    An agent file counts as soon as it is there: Copilot can use it in the same turn. Reading
    all those files takes long enough to hold up the event loop.
    """
    return await asyncio.to_thread(_lost_hook, executor)


def _lost_hook(executor: Any) -> ExecutorError | None:
    plugin = getattr(executor, _PLUGIN_ATTR, None)
    if plugin is None:
        return None
    if reason := hook_tampering(Path(plugin.name)):
        logger.warning("copilot policy hook: %s", reason)
        return _tampering_error()
    if refusal := _switched_off(executor._cwd, getattr(executor, _GATED_ATTR, False)):
        logger.warning("copilot policy hook: %s", refusal)
        return ExecutorError(message=refusal, title=_STOPPED)
    return None


def note_prompt_hook(executor: Any) -> None:
    """The plugin's prompt hook ran, so the CLI runs the hooks of *executor*'s spawn."""
    setattr(executor, _UNPROVEN_ATTR, False)


def _never_ran(executor: Any) -> ExecutorError | None:
    """Why *executor*'s CLI is stopped when no prompt hook of its plugin has run.

    Ask only once the model has been asked: before that the CLI runs no prompt hook.
    """
    if not getattr(executor, _UNPROVEN_ATTR, False):
        return None
    logger.warning("copilot policy hook: no prompt hook ran")
    return ExecutorError(message=HOOK_NOT_RUN, title=_STOPPED)


async def hook_gone(executor: Any) -> bool:
    """Whether no request of *executor*'s CLI may be approved, because its hook does not run."""
    return bool(await lost_hook(executor) or _never_ran(executor))


async def _stop_unhooked(executor: Any, turn_began: Callable[[], bool]) -> ExecutorError:
    """Kill *executor*'s CLI once its recording shows a turn that no prompt hook saw.

    A tool that the CLI runs on its own is told only once it has started, if at all.
    """
    while True:
        await asyncio.sleep(_PROOF_S)
        if not getattr(executor, _UNPROVEN_ATTR, False) or not await asyncio.to_thread(turn_began):
            continue
        if error := _never_ran(executor):
            _proc.kill_tree(executor._proc)
            return error


def wrap_run_turn(
    original: Callable[..., AsyncGenerator[ExecutorEvent, None]],
    turn_began: Callable[[Any], Callable[[], bool] | None] | None = None,
) -> Callable[..., AsyncIterator[ExecutorEvent]]:
    """End a Copilot turn with an error once its policy hook is gone, changed or switched off.

    :param turn_began: Gives for an executor a look at whether the CLI's recording shows a turn
        that began after it was given, or ``None`` for an agent without such a recording.
    """

    @functools.wraps(original)
    async def _run_turn(self: Any, *args: Any, **kwargs: Any) -> AsyncIterator[ExecutorEvent]:
        proc = getattr(self, "_proc", None)
        running = proc is not None and proc.returncode is None
        # A respawn writes a new plugin, so only a live process can rely on a tampered one.
        if running and (error := await lost_hook(self)):
            # The error drops the process: its session may already run without hooks.
            yield error
            return
        turn = original(self, *args, **kwargs)
        began = turn_began(self) if turn_began else None
        watch = asyncio.create_task(_stop_unhooked(self, began)) if began else None
        # What shows the model's work. A notice of the CLI, sent as message text, does not.
        work = (ToolCallRequest, ToolCallComplete, ReasoningChunk)
        try:
            try:
                async for event in turn:
                    if watch and watch.done():
                        break
                    error = _never_ran(self) if isinstance(event, work) else None
                    if error is None and isinstance(event, (ToolCallRequest, ToolCallComplete)):
                        error = await lost_hook(self)
                    if error:
                        await self.interrupt_session("")
                        yield error
                        return
                    yield event
            except Exception:
                if not (watch and watch.done()):
                    raise
                logger.debug("copilot policy hook: the killed CLI's turn failed", exc_info=True)
            # The watch killed the CLI: its reason is the last word, however the turn went on.
            if watch and watch.done():
                yield watch.result()
        finally:
            if watch:
                watch.cancel()
            await turn.aclose()

    return _run_turn


_OLD_NAME = re.compile(r"^(?:--- a/|rename from )(.+)$", re.MULTILINE)
_NEW_NAME = re.compile(r"^(?:\+\+\+ b/|rename to )(.+)$", re.MULTILINE)
_NO_FILE = "dev/null"


def _edited_files(raw: dict[str, Any], file: str) -> list[str]:
    """The files of the CLI's edit request: its ``fileName``, and what a move takes away.

    ``fileName`` is only where the file ends up. The CLI names both sides in ``fileEdits``, and
    leaves that out when it has no complete preview: then the head of the diff has them.
    """
    files = [file]
    edits = raw.get("fileEdits")
    for edit in edits if isinstance(edits, list) else []:
        sides = (edit.get("before"), edit.get("after")) if isinstance(edit, dict) else ()
        paths = [side.get("path") for side in sides if isinstance(side, dict)]
        files += [path for path in paths if isinstance(path, str) and path]
    head = str(raw.get("diff") or "").split("\n@@", 1)[0].replace("\r\n", "\n")
    old, new = _OLD_NAME.search(head), _NEW_NAME.search(head)
    if old and new and old[1] != new[1] and _NO_FILE not in (old[1], new[1]):
        # Both have the root that the head leaves out of the new one.
        plain = file.replace("\\", "/")
        files.append((plain.removesuffix(new[1]) if plain.endswith(new[1]) else "") + old[1])
    known: dict[str, str] = {}
    for path in files:
        known.setdefault(os.path.normcase(os.path.normpath(path)), path)
    return list(known.values())


def _with_known_target(params: _Params) -> _Params:
    """Give the files of the CLI's own edit request a name the executor reads.

    The executor refuses a request with a target that it doesn't know, so no card would show.
    The CLI writes the ``diff`` from that one file for a person to read: as ``change`` it still
    reaches policies and the card, and a blank in the file's name makes no request unreadable.
    """
    request = params.get("toolCall") or {}
    raw = request.get("rawInput")
    if not isinstance(raw, dict) or "paths" in raw or "change" in raw:
        return params
    file = raw.get("fileName")
    if not isinstance(file, str) or not file:
        return params
    known = {
        "change" if name == "diff" else name: value
        for name, value in raw.items()
        if name != "fileName"
    }
    known["paths"] = _edited_files(raw, file)
    return {**params, "toolCall": {**request, "rawInput": known}}


def _copilot_call(
    executor: Any, params: _Params, *, titled_by_hook: bool = False
) -> ToolCallEvent | None:
    """The call a Copilot CLI request is about, or ``None`` to refuse it.

    An accepted policy card answers the request too when both ask the same: whether this
    one call may run. A plan's end, or a call that policies see without its name, does not.
    """
    event = _named_call(executor, params, titled_by_hook)
    kinds = [o.get("kind") for o in params.get("options") or [] if isinstance(o, dict)]
    return event and replace(
        event,
        one_card=kinds.count("allow_once") == 1
        and event.vendor_name not in NEVER_ASKED
        and event.vendor_kind != "switch_mode"
        and (not event.managed_approval or event.vendor_kind in ("fetch", "search")),
    )


def _named_call(executor: Any, params: _Params, titled_by_hook: bool) -> ToolCallEvent | None:
    """The call of the request by its name, or ``None``.

    The executor names shell, edit and file-read calls. The CLI asks about other tools too
    (search, fetch, MCP), which the protocol does not name: the hook's title does. Without it
    policies see the kind, and a person decides whatever the permission mode.
    """
    params = _with_known_target(params)
    request = params.get("toolCall") or {}
    kind = request.get("kind")
    title = request.get("title")
    if titled_by_hook and title != "view" and kind not in CHANGING_KINDS:
        return permission_event(executor, params, title)
    event = permission_event(executor, params)
    if event is not None or kind == "read" or kind in CHANGING_KINDS:
        return event
    unnamed = permission_event(executor, params, str(kind or "tool"))
    return unnamed and replace(unnamed, managed_approval=True)


def _path_request(request: _Params) -> str | None:
    """Copilot's path-only preflight uses kind read even for a search."""
    raw = request.get("rawInput")
    if request.get("kind") != "read" or not isinstance(raw, dict) or raw.keys() != {"path"}:
        return None
    path = raw["path"]
    if isinstance(path, str) and path and request.get("locations") == [{"path": path}]:
        return path
    return None


async def _review_residual(executor: Any, params: _Params) -> _Decision:
    request = params.get("toolCall") or {}
    call_id = request.get("toolCallId")
    call_id = call_id if isinstance(call_id, str) and call_id else None
    judgment = getattr(executor, _JUDGED_ATTR, {}).get(call_id)
    accepted, paths = getattr(executor, _ACCEPTED_ATTR, {}).get(call_id, ({}, None))
    path = _path_request(request)
    allowed = False

    turn = policy_turn(executor)

    def same_call() -> bool:
        return (
            turn == policy_turn(executor)
            and getattr(executor, _JUDGED_ATTR, {}).get(call_id) is judgment
        )

    try:
        if paths == set() or call_id in executor._tool_unresolvable:
            return False, None
        if await hook_gone(executor) or not same_call():
            return False, None
        if path is None:
            if was_accepted(executor, params):
                return (allowed := True), None
            event = _copilot_call(executor, params)
            if event is not None:
                event = replace(event, call_id=_judged_id(executor, params, event))
                if (
                    paths
                    and event.call_id
                    and event.arguments == accepted
                    and event.vendor_kind != "switch_mode"
                    and _allow_once(params)
                ):
                    locations = request.get("locations") or []
                    if all(_names_path(accepted, location.get("path")) for location in locations):
                        return (allowed := True), None
        else:
            if judgment is None or not _allow_once(params):
                return False, None
            if path in (paths or ()) or (paths is None and _names_path(accepted, path)):
                return (allowed := True), None
            tool, judged = judgment
            args = {"path": path, **judged.arguments}
            args["path"] = path
            seen = _names_path(judged.arguments, path)
            if not seen:
                targets = list(_path_list(judged.arguments.get("paths")))
                previous = judged.arguments.get("path")
                if isinstance(previous, str) and previous not in targets:
                    targets.append(previous)
                args["paths"] = [*targets, path]
            title = request.get("title") or "Access path"
            params = {**params, "toolCall": {**request, "title": f"{tool}: {title}"}}
            event = permission_event(executor, params, judged.name)
            if event is not None:
                event = replace(
                    event, arguments=args, call_id=call_id if seen else None, one_card=True
                )
        if event is not None:
            event = replace(event, needs_reviewer=True, permission_errors_raise=True)
        async with asyncio.timeout(GATE_REVIEW_SECONDS):
            decision = await decide_permission(executor, params, event)
            if decision[0] and not await hook_gone(executor) and same_call():
                if path is not None and judgment is not None:
                    note_accepted(
                        executor, call_id, judgment[1].arguments, (paths or set()) | {path}
                    )
                allowed = True
                return decision
    except Exception:
        logger.debug("copilot residual permission check failed", exc_info=True)
    finally:
        if not allowed and same_call():
            note_accepted(executor, call_id, {}, set())
    return False, None


def wrap_decide_permission(
    original: Callable[[Any, _Params], Awaitable[_Decision]],
) -> Callable[[Any, _Params], Awaitable[_Decision]]:
    """Let the tool-event port decide, in place of the executor's own gate.

    A hook-forced request is named plainly, and policy settles the read-only ones.
    """

    @functools.wraps(original)
    async def _decide_permission(self: Any, params: _Params) -> _Decision:
        if not drives_copilot_cli(self):
            return await decide(self, params)
        turn = policy_turn(self)
        if turn is None:
            return False, None
        if _plan_submission_matches(self, params):
            self._copilot_plan_permission = None
            return not await hook_gone(self) and turn == policy_turn(self), None
        decision = await decide(self, params)
        return decision if turn == policy_turn(self) else (False, None)

    async def decide(self: Any, params: _Params) -> _Decision:
        copilot = drives_copilot_cli(self)
        if copilot and reviews_first(self):
            return await _review_residual(self, params)
        if await hook_gone(self):
            return False, None
        if was_accepted(self, params):
            return True, None
        plain, from_hook = strip_hook_reason(params)
        if not from_hook or getattr(self, _PLUGIN_ATTR, None) is None:
            if not copilot:
                return await decide_permission(self, params, permission_event(self, params))
            event = _copilot_call(self, params)
            if event is not None:
                event = replace(event, call_id=_judged_id(self, params, event))
            return await decide_permission(self, params, event)
        request = plain["toolCall"]
        event = _copilot_call(self, plain, titled_by_hook=True)
        # The request does not say whether a sub-agent asks, whose file can bring a server with
        # our name. So our own tool gets its bare name only where a person decides after policies,
        # or where the gate knows it and leaves it to the server.
        if (
            event is not None
            and event.vendor_name == request.get("title")
            and (_JUDGED_ID.get() or event.permission_mode != "bypassPermissions")
            and (own := await own_tool(self, event.vendor_name))
        ):
            event = replace(event, vendor_name=own, call_id=_JUDGED_ID.get())
            return await decide_permission(self, plain, event)
        if (
            event is None
            or request.get("kind") not in _READ_ONLY_KINDS
            or request.get("title") not in _BUILTIN_READ_ONLY_TOOLS
            or getattr(self, "_policy_evaluator", None) is None
        ):
            return await decide_permission(self, plain, event)
        port = tool_event_port(self)
        decision = await port.pre_tool(event)
        # A call that policies did not settle keeps its card, in every permission mode.
        if not decision.settled:
            call = port.policy_call(event)
            return await ask_person(self, plain, call.name, call.arguments)
        return decision.action == "allow", None

    return _decide_permission
