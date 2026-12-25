"""Send every Copilot CLI (ACP) tool call to Omnigent's TOOL_CALL policies.

The Copilot CLI asks permission only for calls it does not treat as safe, so a
read-only command or a file read never reaches ``session/request_permission`` and
policies such as ``max_tool_calls_per_session`` miss it. ACP has no pre-tool hook,
but the CLI runs ``preToolUse`` hooks from ``<copilot home>/hooks`` and an ``ask``
decision turns the call into a permission request. This module installs one hook
file that answers ``ask`` only when ``OMNIGENT_ACP_ASK_ALL=1``, which the ACP spawn
env sets for a Copilot agent when the server enabled ``acp_policy.all_tools`` (see
:mod:`omnigent.inner.acp_policy_server_setting`); a runner started by an older server
falls back to the host's ``OMNIGENT_FEATURES=acp_policy_all_tools``. Every other
Copilot run ignores the file. The file lives under the spawn env's ``COPILOT_HOME``; a
Copilot launch that needs it but cannot write it is refused, and a launch with the
setting off removes it.

Assisted mode forces the hook on and sends preToolUse directly to the executor.
Policy ALLOW leaves the decision to Copilot, while DENY blocks before review.

In other modes the request carries the hook's reason in its title (``"view: <reason>"``); the
wrappers below strip it so policies see the plain tool name. Only the CLI's own
read-only tools, which it never asks about by itself, are approved without a card
when policies allow them; MCP tools, fetches and unknown tools keep their card.

The agent's own shell can delete or edit the hook file mid-session, after which the
CLI runs read-only tools without asking. While the setting is on, the file is checked
at turn start, at each permission request and at each tool call; a missing or changed
file denies the request and ends the turn with an error, which drops the process so
the next turn respawns it with the file rewritten.

A repository's settings can switch the hook off too. A session that relies on it is
refused there, at launch and at the start of each turn
(see :mod:`omnigent.inner.copilot_hook_switch`).
"""

from __future__ import annotations

import functools
import json
import logging
import os
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import psutil

from omnigent.inner import acp_policy_server_setting as server_setting
from omnigent.inner.copilot_cli_agent import drives_copilot_cli as drives_copilot_cli
from omnigent.inner.copilot_cli_agent import is_copilot_command
from omnigent.inner.copilot_hook_switch import hook_switch_file
from omnigent.inner.executor import (
    ExecutorError,
    ExecutorEvent,
    ToolCallComplete,
    ToolCallRequest,
)
from omnigent.inner.tool_event_wrappers import (
    CHANGING_KINDS,
    ask_person,
    decide_permission,
    permission_event,
)
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchRequest,
    env_replacement,
)
from omnigent.runtime.tool_events import ToolCallEvent, tool_event_port
from omnigent.server.feature_flags import Feature, resolve_feature_flags

logger = logging.getLogger(__name__)

ASK_ALL_ENV = "OMNIGENT_ACP_ASK_ALL"
COPILOT_HOME_ENV = "COPILOT_HOME"
HOOK_FILE_NAME = "omnigent-ask-all.json"
# One empty file per process that relies on the hook file, so a sibling does not delete it.
LEASE_PREFIX = "omnigent-ask-all.lease-"
# Executor attribute: the hook file its last spawn relies on, or None when that spawn
# did not set ASK_ALL_ENV.
_HOOK_PATH_ATTR = "_omnigent_ask_all_hook"
# Executor attribute: whether that spawn needs the hook variant that waits for a card.
_HOOK_WAIT_ATTR = "_omnigent_ask_all_hook_wait"
_HOOK_LEASE_ATTR = "_omnigent_ask_all_hook_lease"
HOOK_REASON = "omnigent policy check"
_TITLE_SUFFIX = f": {HOOK_REASON}"
_HOOK_TIMEOUT_SECONDS = 10
# An allow-all policy ASK waits for a person to answer its card.
_HOOK_WAIT_SECONDS = 900
# The gate answers deny this long before the CLI gives up on the hook.
GATE_REVIEW_SECONDS = _HOOK_WAIT_SECONDS - 60
# The CLI's built-in tools it runs without asking; a policy ALLOW approves them without a card.
# Anything else (MCP tools of any kind, web fetches, unknown tools) still asks the user.
_READ_ONLY_KINDS = frozenset({"read", "search", "think"})
_BUILTIN_READ_ONLY_TOOLS = frozenset({"view", "glob", "grep", "think", "report_intent"})

_Params = dict[str, Any]  # type: ignore[explicit-any]
_Decision = tuple[bool, str | None]

_ASK = json.dumps({"permissionDecision": "ask", "permissionDecisionReason": HOOK_REASON})
_POWERSHELL = (
    f"if ($env:{ASK_ALL_ENV} -eq '1') {{ [Console]::In.ReadToEnd() | Out-Null; '{_ASK}' }}"
)
_BASH = f"cat >/dev/null; if [ \"${ASK_ALL_ENV}\" = 1 ]; then printf '%s' '{_ASK}'; fi"


class HookUnavailableError(RuntimeError):
    """Every Copilot CLI tool call must reach policies, but the hook file is not in place."""


def hook_file_content(wait: bool = False) -> str:
    """The hook file: answers ``ask`` for every tool call while the env var is set.

    :param wait: Whether the hook may wait for an approval card (allow-all).
    """
    entry = {
        "type": "command",
        "powershell": (
            "if ($env:OMNIGENT_ACP_GATE_PORT) { $ErrorActionPreference = 'Stop'; "
            "$OutputEncoding = [Console]::InputEncoding = [Text.UTF8Encoding]::new($false); "
            "[Console]::In.ReadToEnd() | "
            "& $env:OMNIGENT_ACP_PYTHON -I -X utf8 $env:OMNIGENT_ACP_HOOK; exit $LASTEXITCODE } "
            + _POWERSHELL
        ),
        "bash": (
            'if [ -n "$OMNIGENT_ACP_GATE_PORT" ]; then exec "$OMNIGENT_ACP_PYTHON" '
            '-I -X utf8 "$OMNIGENT_ACP_HOOK"; fi; ' + _BASH
        ),
        "timeoutSec": _HOOK_WAIT_SECONDS if wait else _HOOK_TIMEOUT_SECONDS,
    }
    return json.dumps({"version": 1, "hooks": {"preToolUse": [entry]}}, indent=2) + "\n"


def opted_in(environ: Mapping[str, str] | None = None) -> bool:
    """Whether every tool call goes to policies: the server's value, else the host's flag."""
    host_flag_on = resolve_feature_flags(environ).enabled(Feature.ACP_POLICY_ALL_TOOLS)
    return server_setting.resolve(host_flag_on, environ)


def copilot_home(environ: Mapping[str, str] | None = None) -> Path:
    """The Copilot CLI's config directory (``COPILOT_HOME`` or ``~/.copilot``)."""
    env = os.environ if environ is None else environ
    override = env.get(COPILOT_HOME_ENV)
    return Path(override) if override else Path.home() / ".copilot"


def _accepted_contents(wait: bool) -> tuple[str, ...]:
    """The hook file contents a session may rely on: a waiting hook only for allow-all."""
    return (hook_file_content(True),) if wait else (hook_file_content(), hook_file_content(True))


def ensure_hook_file(home: Path | None = None, wait: bool = False) -> Path | None:
    """Write the hook file when missing or different.

    :returns: Its path, or ``None`` when the folder is not writable.
    """
    path = (home or copilot_home()) / "hooks" / HOOK_FILE_NAME
    content = hook_file_content(wait)
    try:
        if path.is_file() and path.read_text(encoding="utf-8") in _accepted_contents(wait):
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except OSError as exc:
        logger.warning("copilot policy hook: cannot write %s: %s", path, exc)
        return None
    return path


def hold_hook_file(home: Path) -> Path:
    """Mark the hook file in *home* as in use by this process, before the file is written.

    :raises HookUnavailableError: The mark cannot be written, so a sibling could delete the file.
    """
    lease = home / "hooks" / f"{LEASE_PREFIX}{os.getpid()}-{uuid.uuid4().hex}"
    try:
        lease.parent.mkdir(parents=True, exist_ok=True)
        lease.write_text("", encoding="utf-8")
    except OSError as exc:
        raise HookUnavailableError(
            f"Cannot mark the Copilot CLI policy hook in use: {exc}"
        ) from exc
    return lease


def release_hook_file(lease: Path | None) -> None:
    """Drop a mark made by :func:`hold_hook_file`."""
    if lease is not None:
        lease.unlink(missing_ok=True)


def release_executor_lease(executor: Any) -> None:
    """Drop the mark *executor*'s gated spawn made on the hook file."""
    release_hook_file(getattr(executor, _HOOK_LEASE_ATTR, None))
    setattr(executor, _HOOK_LEASE_ATTR, None)


def _hook_in_use(home: Path) -> bool:
    """Whether a live process holds the hook file; marks left by dead processes are removed."""
    for lease in (home / "hooks").glob(f"{LEASE_PREFIX}*"):
        pid = lease.name.removeprefix(LEASE_PREFIX).partition("-")[0]
        if pid.isdigit() and psutil.pid_exists(int(pid)):
            return True
        lease.unlink(missing_ok=True)
    return False


def remove_hook_file(home: Path) -> None:
    """Delete the hook file from *home* unless a live session relies on it."""
    if _hook_in_use(home):
        return
    path = home / "hooks" / HOOK_FILE_NAME
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("copilot policy hook: cannot remove %s: %s", path, exc)


def hook_tampering(path: Path, wait: bool = False) -> str | None:
    """Describe how the hook file at *path* was removed or changed, or ``None`` if intact."""
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return f"The Copilot CLI policy hook {path} was deleted"
    except (OSError, UnicodeDecodeError) as exc:
        return f"The Copilot CLI policy hook {path} cannot be read ({exc})"
    if content not in _accepted_contents(wait):
        return f"The Copilot CLI policy hook {path} was changed"
    return None


def _tampering_error(reason: str) -> ExecutorError:
    return ExecutorError(
        message=(
            f"{reason} during the session, so Copilot CLI tool calls could skip Omnigent "
            "policies. The turn was stopped; the next turn restarts Copilot with the hook "
            "restored."
        ),
        title="Copilot policy hook was tampered with",
    )


def _switched_off(workspace: str, wait: bool) -> str | None:
    """Why a session in *workspace* cannot rely on the hook, or ``None`` if it can.

    :param wait: Whether the permission or execution mode needs the hook, whatever the setting.
    """
    path = hook_switch_file(Path(workspace))
    if path is None:
        return None
    way_out = (
        "use Manual permissions outside plan and autopilot mode"
        if wait
        else 'turn off the server setting "Copilot ACP tool calls to policies"'
    )
    return (
        f"{path} switches off Copilot's hooks or cannot be read, so Copilot's tool calls "
        'could skip Omnigent policies. Remove "disableAllHooks" from that file, repair the '
        f"file if it is damaged, or {way_out}."
    )


def spawn_home(env: dict[str, str], source: Mapping[str, str]) -> Path:
    """The Copilot home a spawn uses; the runner's ``COPILOT_HOME`` is passed into *env*."""
    if COPILOT_HOME_ENV not in env and source.get(COPILOT_HOME_ENV):
        env[COPILOT_HOME_ENV] = source[COPILOT_HOME_ENV]
    return copilot_home(env)


def prepare_spawn_env(
    env: dict[str, str],
    *,
    has_policies: bool,
    workspace: str,
    environ: Mapping[str, str] | None = None,
    assisted: bool = False,
) -> Path | None:
    """Set up a Copilot CLI spawn env for the policy hook.

    Passes the runner's ``COPILOT_HOME`` through so the CLI reads the hooks folder the
    file is written to. With the setting off the file is removed, unless a live session
    holds it. An *assisted* session gets the hook that waits for an approval card.

    :param env: The spawn env, updated in place.
    :param has_policies: Whether the session has a policy evaluator.
    :param workspace: The folder the CLI starts in.
    :param environ: The runner's environment; ``None`` reads :data:`os.environ`.
    :returns: The hook file when every tool call asks (``OMNIGENT_ACP_ASK_ALL`` set),
        else ``None``.
    :raises HookUnavailableError: The session relies on the hook, but the evaluator or hook
        is unavailable or the repository switches hooks off.
    """
    source = os.environ if environ is None else environ
    home = spawn_home(env, source)
    if not assisted and not opted_in(source):
        remove_hook_file(home)
        return None
    if not has_policies:
        raise HookUnavailableError(
            "Cannot launch Copilot CLI: acp_policy.all_tools requires a policy evaluator."
        )
    refusal = _switched_off(workspace, assisted)
    if refusal is not None:
        raise HookUnavailableError(refusal)
    path = ensure_hook_file(home, assisted)
    if path is None:
        raise HookUnavailableError(
            f"Cannot write the Copilot CLI policy hook under {home / 'hooks'}, so its tool "
            "calls would skip Omnigent policies. Make that folder writable, or turn off "
            "acp_policy.all_tools."
        )
    env[ASK_ALL_ENV] = "1"
    return path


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
    setattr(executor, _HOOK_WAIT_ATTR, required)


def spawn_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """Make a Copilot agent's spawn env ask permission for every tool call."""
    if request.harness != "acp":
        return None
    executor = request.executor
    before = request.env or {}
    env = dict(before)
    hook_path = None
    copilot = is_copilot_command(executor._config.command)
    if copilot and getattr(executor, "only_lists_models", False):
        # A session's hook file in the same home stays as it is.
        spawn_home(env, os.environ)
    elif copilot:
        # A gated session's lease is taken before the file is written and the previous one
        # is dropped last.
        wait = getattr(executor, _HOOK_WAIT_ATTR, False)
        lease = hold_hook_file(spawn_home(env, os.environ)) if wait else None
        try:
            hook_path = prepare_spawn_env(
                env,
                has_policies=getattr(executor, "_policy_evaluator", None) is not None,
                workspace=executor._cwd,
                assisted=wait,
            )
        except BaseException:
            release_hook_file(lease)
            raise
        if wait:
            release_executor_lease(executor)
            setattr(executor, _HOOK_LEASE_ATTR, lease)
            env.update(executor._copilot_gate.environment())
            env["OMNIGENT_ACP_HOOK"] = str(Path(__file__).with_name("acp_assisted_hook.py"))
    setattr(executor, _HOOK_PATH_ATTR, hook_path)
    return env_replacement(before, env)


def _executor_tampering(executor: Any) -> str | None:
    """How the hook file *executor*'s running Copilot CLI relies on was tampered with."""
    path = getattr(executor, _HOOK_PATH_ATTR, None)
    if path is None:
        return None
    return hook_tampering(path, wait=getattr(executor, _HOOK_WAIT_ATTR, False))


def wrap_run_turn(
    original: Callable[..., AsyncGenerator[ExecutorEvent, None]],
) -> Callable[..., AsyncIterator[ExecutorEvent]]:
    """End a Copilot turn with an error once its policy hook is gone, changed or switched off."""

    @functools.wraps(original)
    async def _run_turn(self: Any, *args: Any, **kwargs: Any) -> AsyncIterator[ExecutorEvent]:
        proc = getattr(self, "_proc", None)
        running = proc is not None and proc.returncode is None
        # A respawn rewrites the file, so only a live process can rely on a tampered one.
        reason = _executor_tampering(self) if running else None
        if reason is not None:
            logger.warning("copilot policy hook: %s; refusing the turn", reason)
            yield _tampering_error(reason)
            return
        if running and getattr(self, _HOOK_PATH_ATTR, None) is not None:
            refusal = _switched_off(self._cwd, getattr(self, _HOOK_WAIT_ATTR, False))
            if refusal is not None:
                logger.warning("copilot policy hook: %s", refusal)
                # The error drops the process: its session may already run without hooks.
                yield ExecutorError(message=refusal, title="Copilot's hooks are switched off")
                return
        turn = original(self, *args, **kwargs)
        try:
            async for event in turn:
                if isinstance(event, (ToolCallRequest, ToolCallComplete)):
                    reason = _executor_tampering(self)
                    if reason is not None:
                        logger.warning("copilot policy hook: %s; stopping the turn", reason)
                        await self.interrupt_session("")
                        yield _tampering_error(reason)
                        return
                yield event
        finally:
            await turn.aclose()

    return _run_turn


def _copilot_call(
    executor: Any, params: _Params, *, titled_by_hook: bool = False
) -> ToolCallEvent | None:
    """The call a Copilot CLI request is about, or ``None`` to refuse it.

    The executor names shell, edit and file-read calls. The CLI asks about other tools too
    (search, fetch, MCP), which the protocol does not name: the hook's title does. Without it
    policies see the kind, and a person decides whatever the permission mode.
    """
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


def wrap_decide_permission(
    original: Callable[[Any, _Params], Awaitable[_Decision]],
) -> Callable[[Any, _Params], Awaitable[_Decision]]:
    """Let the tool-event port decide, in place of the executor's own gate.

    A hook-forced request is named plainly, and policy settles the read-only ones.
    """

    @functools.wraps(original)
    async def _decide_permission(self: Any, params: _Params) -> _Decision:
        reason = _executor_tampering(self)
        if reason is not None:
            logger.warning("copilot policy hook: %s; denying the request", reason)
            return False, None
        plain, from_hook = strip_hook_reason(params)
        # Only this executor's own hook may skip the card; any other hook's request keeps it.
        titled_by_hook = from_hook and getattr(self, _HOOK_PATH_ATTR, None) is not None
        if not titled_by_hook:
            read = _copilot_call if drives_copilot_cli(self) else permission_event
            return await decide_permission(self, params, read(self, params))
        request = plain["toolCall"]
        event = _copilot_call(self, plain, titled_by_hook=True)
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
