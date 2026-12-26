"""No native Copilot terminal without Omnigent's policies, and one verdict for each tool call."""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import os
import re
import subprocess
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from fastapi import Request, Response

    from omnigent.inner.datamodel import TerminalEnvSpec

# Copilot drops a hook that calls this machine over plain HTTP, and runs the call, without it.
_ALLOW_LOCAL_HOOKS = "COPILOT_HOOK_ALLOW_LOCALHOST"
# The first version that runs a plugin's hooks in a folder that is not trusted.
_MIN_VERSION = "1.0.119"
# Read after the name: a notice in the output can hold another number.
_VERSION_LINE = re.compile(r"^GitHub Copilot CLI (\d+\.\d+\.\d+(?:-\d+)?)\.?\s*$", re.MULTILINE)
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


def _relay_before_terminal(original: Callable[..., Awaitable[Any]], _module: Any) -> Any:
    """Start the relay first: the hooks need its address, and a call must find it running."""

    @functools.wraps(original)
    async def create(
        session_id: str,
        resource_registry: Any,
        *args: Any,
        ensure_comment_relay: Any = None,
        **options: Any,
    ) -> Any:
        import asyncio

        from omnigent.harnesses.copilot_native import bridge

        bridge_dir = bridge.bridge_dir_for_session_id(session_id)
        await asyncio.to_thread(_end_orphan, session_id, bridge_dir, resource_registry)
        if ensure_comment_relay is not None and options.get("server_client") is not None:
            bridge.prepare_bridge_files(bridge_dir)
            await ensure_comment_relay(
                session_id, explicit_bridge_dir=bridge_dir, await_notify=False
            )
        return await original(
            session_id,
            resource_registry,
            *args,
            ensure_comment_relay=ensure_comment_relay,
            **options,
        )

    return create


def _end_orphan(session_id: str, bridge_dir: Path, resource_registry: Any) -> None:
    """End the terminal a runner left behind; its relay is gone, so its calls are blocked."""
    from omnigent.harnesses.copilot_native import bridge

    terminals = resource_registry.terminal_registry
    current = terminals.get(session_id, "copilot", "main") if terminals is not None else None
    if (current is not None and current.running) or bridge.read_tmux_info(bridge_dir) is None:
        return
    with contextlib.suppress(OSError, RuntimeError):
        bridge.kill_session(bridge_dir)
    with contextlib.suppress(OSError):
        (bridge_dir / bridge._TMUX_FILE).unlink()


def _refuse_without_hook(original: Callable[..., Awaitable[Any]], module: Any) -> Any:
    @functools.wraps(original)
    async def launch_required_terminal(
        self: Any, session_id: str, terminal_name: str, session_key: str, spec: Any, **options: Any
    ) -> Any:
        if options.get("resource_role") == module.COPILOT_NATIVE_TERMINAL_ROLE:
            import asyncio

            spec = await asyncio.to_thread(_with_working_hooks, session_id, spec)
        return await original(self, session_id, terminal_name, session_key, spec, **options)

    return launch_required_terminal


def _with_working_hooks(session_id: str, spec: TerminalEnvSpec) -> TerminalEnvSpec:
    """Return *spec* as it must start, or raise when tool calls would skip the policies."""
    from omnigent._fork.copilot_native_approvals import relay_of
    from omnigent.harnesses.copilot_native import bridge
    from omnigent.inner.copilot_hook_switch import hook_switch_file, hook_switch_reason
    from omnigent.inner.datamodel import OSEnvSpec

    # The launch of native Copilot always sets these.
    assert spec.command and isinstance(spec.os_env, OSEnvSpec) and spec.os_env.cwd
    _require_http_hooks(spec)
    bridge_dir = bridge.bridge_dir_for_session_id(session_id)
    relay = relay_of(bridge_dir)
    if relay is None or not _relay_answers(relay):
        raise _refusal(
            "The part of Omnigent that checks Copilot's tool calls against policies does not "
            "answer. Start the session again; if that does not help, restart the Omnigent host."
        )
    plugin_dir = bridge_dir / bridge._APPROVAL_PLUGIN_DIR
    if str(plugin_dir) not in spec.args:
        raise _refusal(
            f"{plugin_dir} could not be written, so Copilot's tool calls would skip Omnigent "
            "policies. Check that the folder is writable, then start the session again."
        )
    workspace = Path(spec.os_env.cwd)
    folder = _start_folder(spec.args)
    for path in filter(None, map(hook_switch_file, {workspace, workspace / (folder or "")})):
        raise _refusal(f"{hook_switch_reason(path)}, then start the session again.")
    return dataclasses.replace(
        spec,
        # A resumed session would otherwise open in the folder it was last in, unchecked.
        args=[*spec.args, *(() if folder is not None else ("-C", str(workspace)))],
        env={**spec.env, _ALLOW_LOCAL_HOOKS: "1"},
        env_unset=[name for name in spec.env_unset if name.upper() != _ALLOW_LOCAL_HOOKS],
    )


def _started_version(spec: TerminalEnvSpec) -> str | None:
    """Return the version the terminal of *spec* runs, or ``None`` when it cannot be read.

    One program can hold two: its own, and a newer download that it starts unless the
    launch says ``--no-auto-update``. So the question is asked as the launch is made.
    """
    from omnigent._fork.copilot_native_launch import _NO_AUTO_UPDATE
    from omnigent.inner._proc import run_isolated
    from omnigent.inner.secret_env import remove_env_names
    from omnigent.onboarding import harness_install

    assert spec.command
    env = {**os.environ, **spec.env}
    remove_env_names(env, spec.env_unset)
    flags = [arg for arg in spec.args if arg == _NO_AUTO_UPDATE]
    try:
        answer = run_isolated(
            [spec.command, *flags, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_VERSION_TIMEOUT_S,
            env=env,
            cwd=harness_install._cli_probe_cwd(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if answer.returncode != 0:
        return None
    line = _VERSION_LINE.search(answer.stdout or "")
    return line[1] if line else None


def _require_http_hooks(spec: TerminalEnvSpec) -> None:
    from packaging.version import Version

    if any(argument.partition("=")[0] == "--prefer-version" for argument in spec.args):
        raise _refusal(
            "Copilot's argument --prefer-version starts a version that Omnigent cannot check for "
            "support of its policies. Remove it from the session's arguments, then start the "
            "session again."
        )
    version = _started_version(spec)
    if version is None or Version(version) < Version(_MIN_VERSION):
        raise _refusal(
            f"Copilot CLI {version or '(unknown version)'} at {spec.command} cannot send its tool "
            f"calls to Omnigent policies; {_MIN_VERSION} or newer is needed. Update it with "
            "'copilot --no-auto-update update', or remove OMNIGENT_COPILOT_PATH if that names "
            "this program, then start the session again."
        )


def _relay_answers(relay: Any) -> bool:
    """Send one hook request as Copilot does; without a tool's name the answer is a denial."""
    import httpx

    from omnigent._fork.copilot_native_hooks import hook_headers, hook_url

    try:
        response = httpx.post(
            hook_url(relay, "preToolUse"),
            headers=hook_headers(relay),
            json={},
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
                "Copilot's argument --worktree (-w) opens a folder that Omnigent cannot check for "
                "files that switch off policies. Remove it from the session's arguments and "
                "choose a worktree when you create the session."
            )
        if match := _FOLDER_OPTION.fullmatch(argument):
            folder = match[1] or "".join(args[index + 1 : index + 2])
    return folder


def _refusal(message: str) -> Exception:
    from omnigent.errors import ErrorCode, OmnigentError

    return OmnigentError(message, code=ErrorCode.HARNESS_NOT_CONFIGURED)


def _mark_approved(original: Callable[..., Response], _module: Any) -> Any:
    """Tell a person's approval from a plain ALLOW, after which Copilot may still ask."""

    @functools.wraps(original)
    def native_ask_verdict_response(
        phase: Any, result: Any, engine: Any, **options: Any
    ) -> Response:
        response = original(phase, result, engine, **options)
        body = json.loads(bytes(response.body))
        if not _is_copilot(engine.labels) or body.get("result") != "POLICY_ACTION_ALLOW":
            return response
        body["approved"] = True
        if result.data is not None:
            body["data"] = result.data
        return type(response)(content=json.dumps(body), media_type=response.media_type)

    return native_ask_verdict_response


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
        "omnigent.runner.native.orchestration",
        "_auto_create_copilot_terminal",
        _relay_before_terminal,
        "a39bd663add228a2",
        "the relay that answers native Copilot's hooks runs before its terminal",
    )
)
register(
    Patch(
        "omnigent.runner.resource_registry",
        "SessionResourceRegistry.launch_required_terminal",
        _refuse_without_hook,
        "8f38a76b8d4fc452",
        "native Copilot does not start when its tool calls would skip the policies",
    )
)
register(
    Patch(
        "omnigent.server.routes.sessions.routes_hooks",
        "_native_ask_verdict_response",
        _mark_approved,
        "a2d6a07018beaa9c",
        "a call a person approved on a policy card is not asked again by Copilot",
    )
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
        "a6d58890739c2ca4",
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
