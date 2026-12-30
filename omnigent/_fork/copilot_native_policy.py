"""No native Copilot terminal without Omnigent's policies, and one verdict for each tool call."""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import os
import re
import subprocess
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from fastapi import Request

    from omnigent._fork.copilot_native_modes import Modes
    from omnigent.inner.datamodel import TerminalEnvSpec

# Copilot joins short options ("-sC x"). Those named here take the rest as their value, so the
# "C" of "-nCat" belongs to a name; an unknown letter counts as one without a value.
_JOINED = r"-[^-=inprCw]*"
_FOLDER_OPTION = re.compile(rf"{_JOINED}C=?(.*)", re.DOTALL)
_WORKTREE_OPTION = re.compile(rf"--worktree(=.*)?|{_JOINED}w.*", re.DOTALL)
_PROBE_TIMEOUT_S = 10.0
_VERSION_TIMEOUT_S = 30.0
_CHECKED_QUERY = "copilot_checked_call"

# The request whose tool call the hook of native Copilot may have checked already.
_marked_request: ContextVar[Request | None] = ContextVar("copilot_marked_request", default=None)


async def start_relay(
    session_id: str,
    resource_registry: Any,
    publish_event: Callable[[str, dict[str, Any]], None],
    ensure_comment_relay: Any,
) -> None:
    """Start the relay before the terminal: the hooks need its address and must find it running.

    :param ensure_comment_relay: Upstream's starter, or ``None`` for a session without a server.
    """
    import asyncio

    from omnigent._fork.copilot_native_hook_watch import set_terminal
    from omnigent.harnesses.copilot_native import bridge

    bridge_dir = bridge.bridge_dir_for_session_id(session_id)
    set_terminal(
        bridge_dir,
        running=lambda: _running_terminal(resource_registry, session_id) is not None,
        end=functools.partial(_end_terminal, session_id, resource_registry, publish_event),
    )
    await asyncio.to_thread(_end_orphan, session_id, bridge_dir, resource_registry)
    if ensure_comment_relay is not None:
        bridge.prepare_bridge_files(bridge_dir)
        await ensure_comment_relay(session_id, explicit_bridge_dir=bridge_dir, await_notify=False)


async def _end_terminal(
    session_id: str, resource_registry: Any, publish_event: Callable[[str, dict[str, Any]], None]
) -> None:
    """End the terminal as "Stop session" does; the next message starts it again."""
    from omnigent.entities.session_resources import terminal_resource_id
    from omnigent.runner.tool_dispatch import _publish_terminal_deleted_event

    await resource_registry.close_terminal(session_id, terminal_resource_id("copilot", "main"))
    _publish_terminal_deleted_event(
        conversation_id=session_id,
        terminal_name="copilot",
        session_key="main",
        publish_event=publish_event,
    )
    publish_event(session_id, {"type": "session.status", "status": "idle"})


def _end_orphan(session_id: str, bridge_dir: Path, resource_registry: Any) -> None:
    """End the terminal a runner left behind; its relay is gone, so its calls are blocked."""
    from omnigent._fork.copilot_native_windows import leave_former_folder, owner_only
    from omnigent.harnesses.copilot_native import bridge
    from omnigent.native.windows_bridge_cleanup import former_copilot_folder

    if _running_terminal(resource_registry, session_id) is not None:
        return
    former = former_copilot_folder(bridge_dir)
    # Others can write to the temp folder, and the file names the terminal to end.
    folders = [bridge_dir, *([former] if former and owner_only(former) else [])]
    for folder in folders:
        if bridge.read_tmux_info(folder) is None:
            continue
        with contextlib.suppress(OSError, RuntimeError):
            bridge.kill_session(folder)
        with contextlib.suppress(OSError):
            (folder / bridge._TMUX_FILE).unlink()
    leave_former_folder(bridge_dir)


async def launch_with_policies(
    launch: Callable[[TerminalEnvSpec], Awaitable[Any]],
    registry: Any,
    session_id: str,
    spec: TerminalEnvSpec,
    labels: Mapping[str, str],
) -> Any:
    """*launch* the finished *spec*, or raise when its tool calls would skip the policies."""
    import asyncio

    from omnigent._fork.copilot_native_hook_watch import _watches
    from omnigent._fork.copilot_native_modes import Modes, chosen_modes
    from omnigent._fork.copilot_started_modes import MODES, split_mode_args
    from omnigent.harnesses.copilot_native import bridge

    modes = chosen_modes(labels)
    # The runner gives a Factory role's session its default as arguments. Without labels no
    # argument can choose more than manual review.
    args, mode = split_mode_args(spec.args)
    if modes is not None or mode in ("manual", "plan"):
        spec = dataclasses.replace(spec, args=args)
        modes = modes or Modes(*MODES[mode or "manual"])
    bridge_dir = bridge.bridge_dir_for_session_id(session_id)
    earlier = _watches.get(bridge_dir)
    spec = await asyncio.to_thread(_with_working_hooks, session_id, spec, modes)
    running = _running_terminal(registry, session_id)
    if running is None:
        _expect_hooks(session_id)
    elif earlier is not None:
        _watches[bridge_dir].began = earlier.began  # it runs since then
    view = await launch(spec)
    # A terminal that already ran is kept as it is.
    if modes is not None and "-i" in spec.args and running is None:
        await _confirm(registry, session_id, view.id, modes)
    return view


def _expect_hooks(session_id: str) -> None:
    """Ask the terminal that starts now to show that it runs the hooks."""
    from omnigent._fork.copilot_native_approvals import hooks_of
    from omnigent.harnesses.copilot_native import bridge

    if hooks := hooks_of(bridge.bridge_dir_for_session_id(session_id)):
        hooks.ran = False


def _running_terminal(registry: Any, session_id: str) -> Any:
    terminals = registry.terminal_registry
    terminal = terminals.get(session_id, "copilot", "main") if terminals is not None else None
    return terminal if terminal is not None and terminal.running else None


async def _confirm(registry: Any, session_id: str, terminal_id: str, modes: Modes) -> None:
    """Close the terminal again unless Copilot confirms *modes*; until then no message goes in."""
    import asyncio

    from omnigent._fork.copilot_native_modes import confirm_modes

    terminal = _running_terminal(registry, session_id)
    try:
        await asyncio.to_thread(confirm_modes, terminal.socket_path, terminal.tmux_target, modes)
    except BaseException:
        await registry.close_terminal(session_id, terminal_id)
        raise


def _with_working_hooks(
    session_id: str, spec: TerminalEnvSpec, modes: Modes | None
) -> TerminalEnvSpec:
    """Return *spec* as it must start, or raise when tool calls would skip the policies."""
    from omnigent._fork.copilot_native_approvals import hooks_of
    from omnigent._fork.copilot_native_hook_watch import refuse, watch_from
    from omnigent._fork.copilot_native_modes import with_modes
    from omnigent._fork.copilot_native_queue import queue_env
    from omnigent._fork.copilot_repository_mcp import foreign_repository_names
    from omnigent.harnesses.copilot_native import bridge
    from omnigent.inner.copilot_cli_agent import disable_server_args
    from omnigent.inner.copilot_hook_switch import ALLOW_LOOPBACK_HOOKS_ENV, hook_switch_file
    from omnigent.inner.datamodel import OSEnvSpec

    # The launch of native Copilot always sets these.
    assert spec.command and isinstance(spec.os_env, OSEnvSpec) and spec.os_env.cwd
    denies_tools = any(argument.partition("=")[0] == "--deny-tool" for argument in spec.args)
    # Every start comes by here, whatever stored the arguments or the mode.
    if denies_tools and (modes is None or modes.permission == "manual"):
        raise _refusal(
            "GitHub Copilot's argument --deny-tool does not hold with manual approval: a yes on "
            "Omnigent's card runs the tool anyway. Deny the tool in Omnigent's policies instead. "
            f"To remove a stored argument, run 'omnigent copilot --resume {session_id} "
            "--no-color'; it replaces all stored arguments of the session."
        )
    _require_http_hooks(spec)
    bridge_dir = bridge.bridge_dir_for_session_id(session_id)
    hooks = hooks_of(bridge_dir)
    if hooks is None or not _relay_answers(hooks.relay):
        raise _refusal(
            "The part of Omnigent that checks GitHub Copilot's tool calls against policies does "
            "not answer. Start the session again; if that does not help, restart the Omnigent "
            "host."
        )
    plugin_dir = bridge_dir / bridge._APPROVAL_PLUGIN_DIR
    if str(plugin_dir) not in spec.args:
        raise _refusal(
            f"{plugin_dir} could not be written, so GitHub Copilot's tool calls would skip "
            "Omnigent policies. Check that the folder is writable, then start the session again."
        )
    workspace = Path(spec.os_env.cwd)
    folder = _start_folder(spec.args)
    for path in filter(None, map(hook_switch_file, {workspace, workspace / (folder or "")})):
        raise _refusal(refuse(bridge_dir, path))
    started_in = workspace / (folder or "")
    watch_from(bridge_dir, started_in)
    hooks.launched(started_in, modes, denies_tools=denies_tools)
    if modes is not None:
        spec = with_modes(spec, modes)
    return dataclasses.replace(
        spec,
        # A resumed session would otherwise open in the folder it was last in, unchecked.
        args=[
            *spec.args,
            *(() if folder is not None else ("-C", str(workspace))),
            *disable_server_args(foreign_repository_names("copilot-native", str(started_in))),
        ],
        env={
            **spec.env,
            **queue_env(bridge_dir, spec.env),
            **_direct_loopback(spec),
            ALLOW_LOOPBACK_HOOKS_ENV: "1",
        },
        env_unset=[name for name in spec.env_unset if name.upper() != ALLOW_LOOPBACK_HOOKS_ENV],
    )


def _direct_loopback(spec: TerminalEnvSpec) -> dict[str, str]:
    """The variables that keep the terminal's hook calls away from a proxy, if it has one."""
    from omnigent.inner.acp_copilot_policy_hook import keep_loopback_direct

    env = {**(os.environ if spec.inherit_env else {}), **spec.env}
    before = dict(env)
    keep_loopback_direct(env)
    return {name: value for name, value in env.items() if before.get(name) != value}


def _require_http_hooks(spec: TerminalEnvSpec) -> None:
    """Raise when this Copilot is older than the minimum, or its version cannot be read."""
    from omnigent.harness_versions import STATUS_OK, classify_harness_version
    from omnigent.onboarding.fork_copilot_install import (
        copilot_cli_install_spec,
        other_version_refusal,
    )
    from omnigent.onboarding.fork_harness_state import (
        COPILOT_CLI_KEY,
        last_version,
        outdated_sentence,
    )

    if reason := other_version_refusal(spec.args):
        raise _refusal(reason)
    assert spec.command
    try:
        version = _reported_version(spec)
    except subprocess.TimeoutExpired:
        # A slow program is not an old one: what the same file said before counts.
        version = last_version(spec.command)
        if version is None:
            raise _refusal(
                f"GitHub Copilot at {spec.command} did not report its version within "
                f"{_VERSION_TIMEOUT_S:.0f} seconds, so Omnigent cannot tell whether its "
                "policies would apply. Start the session again; if this repeats, run "
                "'copilot --version' on the host and see what holds it up."
            ) from None
    minimum = copilot_cli_install_spec().min_version
    status = classify_harness_version(
        binary_present=True, installed=version, minimum=minimum, latest=None
    )
    if version is None or status != STATUS_OK:
        raise _refusal(outdated_sentence(COPILOT_CLI_KEY, spec.command, version))


def _reported_version(spec: TerminalEnvSpec) -> str | None:
    """Ask the program for its version as the terminal will start it, ``None`` when unreadable.

    No kept answer while the program answers: a newer version downloads beside an unchanged
    program. That can only raise the version between this check and the start.
    """
    from omnigent.inner._proc import run_isolated
    from omnigent.inner.secret_env import remove_env_names
    from omnigent.onboarding.fork_harness_state import remember_version
    from omnigent.onboarding.harness_install import (
        _binary_signature,
        _cli_probe_cwd,
        _parse_harness_cli_version,
    )

    assert spec.command
    env = {**os.environ, **spec.env}
    remove_env_names(env, spec.env_unset)
    file = _binary_signature(spec.command)
    try:
        answer = run_isolated(
            [spec.command, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_VERSION_TIMEOUT_S,
            cwd=_cli_probe_cwd(),
            env=env,
        )
    except OSError:
        return None
    if answer.returncode != 0:
        return None
    output = f"{answer.stdout or ''}\n{answer.stderr or ''}"
    version = _parse_harness_cli_version(output)
    remember_version(file, version)
    return version


def _relay_answers(relay: Any) -> bool:
    """Send one hook request as Copilot does; without a tool's name the answer is a denial."""
    import httpx

    from omnigent._fork.copilot_native_hooks import START_CHECK, hook_headers, hook_url

    try:
        response = httpx.post(
            hook_url(relay, "preToolUse"),
            headers=hook_headers(relay),
            json=START_CHECK,
            timeout=_PROBE_TIMEOUT_S,
            trust_env=False,
        )
        return bool(response.json()["permissionDecision"] == "deny")
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return False


def _start_folder(args: list[str]) -> str | None:
    """Return the folder the person's arguments start Copilot in, ``None`` for the session's."""
    folder = None
    for index, argument in enumerate(args):
        if _WORKTREE_OPTION.fullmatch(argument):
            raise _refusal(
                "GitHub Copilot's argument --worktree (-w) opens a folder that Omnigent cannot "
                "check for files that switch off policies. Remove it from the session's arguments "
                "and choose a worktree when you create the session."
            )
        if match := _FOLDER_OPTION.fullmatch(argument):
            folder = match[1] or "".join(args[index + 1 : index + 2])
    return folder


def _refusal(message: str) -> Exception:
    from omnigent.errors import ErrorCode, OmnigentError

    return OmnigentError(message, code=ErrorCode.HARNESS_NOT_CONFIGURED)


def _is_copilot(labels: Any) -> bool:
    from omnigent._wrapper_labels import COPILOT_NATIVE_WRAPPER_VALUE, WRAPPER_LABEL_KEY

    return bool(labels.get(WRAPPER_LABEL_KEY) == COPILOT_NATIVE_WRAPPER_VALUE)


def _mark_checked_call(original: Callable[..., str], _module: Any) -> Any:
    @functools.wraps(original)
    def mcp_url(self: Any) -> str:
        from omnigent._fork.copilot_native_hooks import checked_call

        digest = checked_call.get()
        return original(self) + (f"?{_CHECKED_QUERY}={digest}" if digest else "")

    return mcp_url


def _remember_marked_request(original: Callable[..., Awaitable[Any]], _module: Any) -> Any:
    @functools.wraps(original)
    async def handle_mcp_tools_call(
        *args: Any, request: Request | None = None, **options: Any
    ) -> Any:
        marked = request is not None and _CHECKED_QUERY in request.query_params
        token = _marked_request.set(request if marked else None)
        try:
            return await original(*args, request=request, **options)
        finally:
            _marked_request.reset(token)

    return handle_mcp_tools_call


def _one_verdict(original: Callable[..., Awaitable[Any]], module: Any) -> Any:
    """Accept the verdict the hook got for this very call, when the session's runner says so."""

    @functools.wraps(original)
    async def evaluate_policy_with_fresh_engine(
        session_id: str, spec: Any, conversation_store: Any, conv: Any, ctx: Any
    ) -> Any:
        request = _marked_request.get()
        if request is None or not _has_verdict(request, conv, ctx):
            return await original(session_id, spec, conversation_store, conv, ctx)
        import asyncio

        from omnigent.policies.types import PolicyAction, PolicyResult

        async with module._policy_evaluation_lock(session_id):
            engine = await asyncio.to_thread(
                module._build_policy_engine_for_context,
                spec,
                session_id,
                conversation_store,
                conv,
                ctx,
            )
        return engine, PolicyResult(action=PolicyAction.ALLOW)

    return evaluate_policy_with_fresh_engine


def _has_verdict(request: Request, conv: Any, ctx: Any) -> bool:
    from omnigent._fork.copilot_native_hooks import call_digest
    from omnigent.policies.types import Phase
    from omnigent.server.mcp_identity import runner_authorized

    if ctx.phase != Phase.TOOL_CALL or not _is_copilot(conv.labels):
        return False
    digest = call_digest(ctx.content["name"], ctx.content["arguments"])
    return request.query_params[_CHECKED_QUERY] == digest and runner_authorized(
        request, conv, bound_only=True
    )


register(
    Patch(
        "omnigent.runner.proxy_mcp_manager",
        "ProxyMcpManager._mcp_url",
        _mark_checked_call,
        "6d0ebdf871024e7f",
        "tell the server which call of our own tools native Copilot's hook has checked",
    )
)
register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_handle_mcp_tools_call",
        _remember_marked_request,
        "50101796fee40bca",
        "hand the runner's mark to the policy evaluation of the call",
    )
)
register(
    Patch(
        "omnigent.server.routes._sessions.orchestration",
        "_evaluate_policy_with_fresh_engine",
        _one_verdict,
        "45ea58efe8966956",
        "native Copilot's calls of our own tools are evaluated once, in its hook",
    )
)
