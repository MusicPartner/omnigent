"""Send every Copilot CLI (ACP) tool call to Omnigent's TOOL_CALL policies.

The Copilot CLI asks permission only for calls it does not treat as safe, so a
read-only command or a file read never reaches ``session/request_permission`` and
policies such as ``max_tool_calls_per_session`` miss it. ACP has no pre-tool hook,
but an ``ask`` from one of the CLI's ``preToolUse`` hooks turns the call into a
permission request. A session gets such a hook when the server enabled
``acp_policy.all_tools`` (see :mod:`omnigent.inner.acp_policy_server_setting`); a runner
started by an older server falls back to the host's
``OMNIGENT_FEATURES=acp_policy_all_tools``.

The hook is a plugin in a private folder of this process, named with ``--plugin-dir``.
Plugin hooks run after the user's and the repository's, so policies see a command as those
hooks left it, and a repository's ``allow`` cannot override this ``ask`` or ``deny``. A
launch that needs the plugin but cannot write it is refused.

A gated session (see :mod:`omnigent.inner.copilot_cli_modes`) always has the plugin, and
its hook asks the executor instead: policy ALLOW leaves the decision to Copilot, DENY
blocks before review. An assisted session in a repository whose own hooks could then
approve the call asks a person, as in manual mode.

In other modes the request carries the hook's reason in its title (``"view: <reason>"``); the
wrappers below strip it so policies see the plain tool name. Only the CLI's own
read-only tools, which it never asks about by itself, are approved without a card
when policies allow them; MCP tools, fetches and unknown tools keep their card.

The agent's own shell can delete or edit the plugin mid-session, after which the CLI runs
read-only tools without asking. The plugin is checked at turn start, at each permission
request and at each tool call; a missing or changed file denies the request and ends the
turn with an error, which drops the process so the next turn respawns it with a new plugin.

A repository's settings can switch the hook off too. A session that relies on it is
refused there, at launch and at the start of each turn
(see :mod:`omnigent.inner.copilot_hook_switch`).
"""

from __future__ import annotations

import functools
import json
import logging
import os
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import psutil

from omnigent.inner import acp_policy_server_setting as server_setting
from omnigent.inner.copilot_cli_agent import drives_copilot_cli as drives_copilot_cli
from omnigent.inner.copilot_cli_agent import is_copilot_command
from omnigent.inner.copilot_hook_switch import hook_switch_file, repository_hooks_may_answer
from omnigent.inner.datamodel import OSEnvSpec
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

# Not the names the hook file of older releases reads, so a leftover file stays silent.
ASK_ALL_ENV = "OMNIGENT_ACP_POLICY_ASK"
GATE_PORT_ENV = "OMNIGENT_ACP_POLICY_GATE_PORT"
# Executor attribute: the folder of the plugin its last spawn relies on, or None.
_PLUGIN_ATTR = "_omnigent_policy_plugin"
# Executor attribute: whether that spawn sends every call to its gate.
_GATED_ATTR = "_omnigent_policy_gated"
# Executor attribute: whether that spawn, though assisted, asks a person.
_ASKS_PERSON_ATTR = "_omnigent_policy_asks_person"
HOOK_REASON = "omnigent policy check"
_TITLE_SUFFIX = f": {HOOK_REASON}"
# A policy ASK waits for a person to answer its card. A hook that times out blocks nothing.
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
# Forwards the call to the gate if the session has one, else answers `ask`.
_HOOK = {
    "type": "command",
    "powershell": (
        f"if ($env:{GATE_PORT_ENV}) {{ $ErrorActionPreference = 'Stop'; "
        "$OutputEncoding = [Console]::InputEncoding = [Text.UTF8Encoding]::new($false); "
        "[Console]::In.ReadToEnd() | "
        "& $env:OMNIGENT_ACP_PYTHON -I -X utf8 $env:OMNIGENT_ACP_HOOK; exit $LASTEXITCODE } "
        f"if ($env:{ASK_ALL_ENV} -eq '1') {{ [Console]::In.ReadToEnd() | Out-Null; '{_ASK}' }}"
    ),
    "bash": (
        f'if [ -n "${GATE_PORT_ENV}" ]; then exec "$OMNIGENT_ACP_PYTHON" '
        '-I -X utf8 "$OMNIGENT_ACP_HOOK"; fi; '
        f"cat >/dev/null; if [ \"${ASK_ALL_ENV}\" = 1 ]; then printf '%s' '{_ASK}'; fi"
    ),
    "timeoutSec": _HOOK_WAIT_SECONDS,
}
PLUGIN_FILES = {
    "plugin.json": json.dumps(
        {"name": "omnigent-policy", "version": "1.0.0", "hooks": "hooks.json"}
    ),
    "hooks.json": json.dumps({"version": 1, "hooks": {"preToolUse": [_HOOK]}}, indent=2),
}


class HookUnavailableError(RuntimeError):
    """Every Copilot CLI tool call must reach policies, but the hook is not in place."""


def opted_in(environ: Mapping[str, str] | None = None) -> bool:
    """Whether every tool call goes to policies: the server's value, else the host's flag."""
    host_flag_on = resolve_feature_flags(environ).enabled(Feature.ACP_POLICY_ALL_TOOLS)
    return server_setting.resolve(host_flag_on, environ)


def _write_plugin() -> tempfile.TemporaryDirectory[str]:
    try:
        plugin = tempfile.TemporaryDirectory(
            prefix="omnigent-copilot-policy-", ignore_cleanup_errors=True
        )
        for name, content in PLUGIN_FILES.items():
            Path(plugin.name, name).write_text(content, encoding="utf-8")
    except OSError as exc:
        raise HookUnavailableError(
            f"Cannot write the Copilot CLI policy hook ({exc}), so its tool calls would skip "
            "Omnigent policies. Make the temporary folder writable, or turn off "
            "acp_policy.all_tools."
        ) from exc
    return plugin


def drop_plugin(executor: Any) -> None:
    """Delete the plugin of *executor*'s last spawn."""
    plugin = getattr(executor, _PLUGIN_ATTR, None)
    setattr(executor, _PLUGIN_ATTR, None)
    if plugin is not None:
        plugin.cleanup()


def _remove_old_hook_file(home: Path) -> None:
    """Delete the hook file older releases shared, unless a live process marks it in use."""
    hooks = home / "hooks"
    prefix = "omnigent-ask-all.lease-"
    try:
        for lease in hooks.glob(f"{prefix}*"):
            pid = lease.name.removeprefix(prefix).partition("-")[0]
            if pid.isdigit() and psutil.pid_exists(int(pid)):
                return
            lease.unlink(missing_ok=True)
        (hooks / "omnigent-ask-all.json").unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("copilot policy hook: cannot clean up %s: %s", hooks, exc)


def hook_tampering(plugin: Path) -> str | None:
    """Describe how a file of the *plugin* was removed or changed, or ``None`` if intact."""
    for name, expected in PLUGIN_FILES.items():
        path = plugin / name
        try:
            content = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return f"The Copilot CLI policy hook {path} was deleted"
        except (OSError, UnicodeDecodeError) as exc:
            return f"The Copilot CLI policy hook {path} cannot be read ({exc})"
        if content != expected:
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


def _switched_off(workspace: str, gated: bool) -> str | None:
    """Why a session in *workspace* cannot rely on the hook, or ``None`` if it can.

    :param gated: Whether the permission or execution mode needs the hook, whatever the setting.
    """
    path = hook_switch_file(Path(workspace))
    if path is None:
        return None
    way_out = (
        "use Manual permissions outside plan and autopilot mode"
        if gated
        else 'turn off the server setting "Copilot ACP tool calls to policies"'
    )
    return (
        f"{path} switches off Copilot's hooks or cannot be read, so Copilot's tool calls "
        'could skip Omnigent policies. Remove "disableAllHooks" from that file, repair the '
        f"file if it is damaged, or {way_out}."
    )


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


def asks_person(executor: Any) -> bool:
    """Whether a person, not Copilot's review, decides the calls of this assisted session."""
    return getattr(executor, _ASKS_PERSON_ATTR, False)


def spawn_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """Give a Copilot agent the policy plugin when its tool calls must all reach policies."""
    executor = request.executor
    if request.harness != "acp" or not is_copilot_command(executor._config.command):
        return None
    before = request.env or {}
    env = dict(before)
    # The CLI must use the login and settings that Omnigent reads on this host.
    if home := os.environ.get("COPILOT_HOME"):
        env.setdefault("COPILOT_HOME", home)
    if not getattr(executor, "only_lists_models", False):
        _remove_old_hook_file(Path(env.get("COPILOT_HOME") or Path.home() / ".copilot"))
        drop_plugin(executor)
        gated = getattr(executor, _GATED_ATTR, False)
        if gated or opted_in(os.environ):
            env.update(_rely_on_hook(executor, gated))
    return env_replacement(before, env)


def _rely_on_hook(executor: Any, gated: bool) -> dict[str, str]:
    """Write *executor*'s plugin and return the variables its hook reads.

    :raises HookUnavailableError: The evaluator or hook is unavailable, or the repository
        switches hooks off.
    """
    if getattr(executor, "_policy_evaluator", None) is None:
        raise HookUnavailableError(
            "Cannot launch Copilot CLI: acp_policy.all_tools requires a policy evaluator."
        )
    refusal = _switched_off(executor._cwd, gated)
    if refusal is not None:
        raise HookUnavailableError(refusal)
    # The gate leaves an allowed call undecided, so a repository's hook could approve it.
    asks = executor._config.permission_mode == "assisted" and repository_hooks_may_answer(
        Path(executor._cwd)
    )
    setattr(executor, _ASKS_PERSON_ATTR, asks)
    setattr(executor, _PLUGIN_ATTR, _write_plugin())
    env = {ASK_ALL_ENV: "1"}
    if gated and not asks:
        env.update(executor._copilot_gate.environment())
        env["OMNIGENT_ACP_HOOK"] = str(Path(__file__).with_name("acp_assisted_hook.py"))
    return env


def _with_read_root(os_env: OSEnvSpec, folder: str) -> OSEnvSpec:
    """*os_env* with *folder* readable in its sandbox, if it has one."""
    from omnigent.inner.sandbox import _default_sandbox_for_platform

    sandbox = os_env.sandbox or _default_sandbox_for_platform()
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


def _executor_tampering(executor: Any) -> str | None:
    """How the plugin *executor*'s running Copilot CLI relies on was tampered with."""
    plugin = getattr(executor, _PLUGIN_ATTR, None)
    return None if plugin is None else hook_tampering(Path(plugin.name))


def wrap_run_turn(
    original: Callable[..., AsyncGenerator[ExecutorEvent, None]],
) -> Callable[..., AsyncIterator[ExecutorEvent]]:
    """End a Copilot turn with an error once its policy hook is gone, changed or switched off."""

    @functools.wraps(original)
    async def _run_turn(self: Any, *args: Any, **kwargs: Any) -> AsyncIterator[ExecutorEvent]:
        proc = getattr(self, "_proc", None)
        running = proc is not None and proc.returncode is None
        # A respawn writes a new plugin, so only a live process can rely on a tampered one.
        reason = _executor_tampering(self) if running else None
        if reason is not None:
            logger.warning("copilot policy hook: %s; refusing the turn", reason)
            yield _tampering_error(reason)
            return
        if running and getattr(self, _PLUGIN_ATTR, None) is not None:
            refusal = _switched_off(self._cwd, getattr(self, _GATED_ATTR, False))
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
        titled_by_hook = from_hook and getattr(self, _PLUGIN_ATTR, None) is not None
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
