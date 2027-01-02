"""Copilot CLI over ACP: permission and execution modes around the shared ACP executor.

The modes live in :mod:`omnigent.inner.copilot_cli_modes`, the managed route in
:mod:`omnigent._fork.copilot_routes`. A turn is also checked against the policy hook of
:mod:`omnigent.inner.acp_copilot_policy_hook`, the outermost wrapper around it.

Also here: what a model look-up starts and leaves behind, and the person's Copilot variables
that a host passes to its runners.
"""

# ruff: noqa: ARG001

from __future__ import annotations

import functools
import logging
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register
from omnigent.inner.copilot_cli_agent import disable_server_args, drives_copilot_cli
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

_EXECUTOR = "omnigent.inner.acp_executor"
_logger = logging.getLogger(__name__)


def _disabled_mcp_args(program: str) -> list[str]:
    """A ``--disable-mcp-server`` option for each MCP server the person has configured."""
    from omnigent._fork.copilot_inventory import CopilotListingError, copilot_mcp_servers

    try:
        servers = copilot_mcp_servers(shutil.which(program) or program)
    except CopilotListingError as exc:
        _logger.warning("The model look-up starts the MCP servers: %s", exc)
        return []
    return disable_server_args(server.summary["name"] for server in servers)


async def _remove_session_folder(session_id: str) -> None:
    """Delete the folder Copilot keeps for *session_id*."""
    from omnigent.harnesses.copilot_native.bridge import copilot_session_state_dir
    from omnigent.native.windows_bridge_cleanup import remove_with_retries

    try:
        if str(uuid.UUID(session_id)) != session_id.lower():
            return
    except ValueError:
        return
    folder = copilot_session_state_dir(session_id)
    # A link would lead the delete somewhere else.
    if folder.resolve().parent == folder.parent.resolve():
        await remove_with_retries([folder], timeout=2)


def _quiet_model_probe(original: Any, module: Any) -> Any:
    """A model look-up starts none of the person's MCP servers and leaves no session folder."""

    @functools.wraps(original)
    def probe_executor_class() -> type:
        base: Any = original()

        class _QuietProbe(base):
            async def _start_process(self) -> None:
                import asyncio

                if drives_copilot_cli(self):
                    self._argv += await asyncio.to_thread(_disabled_mcp_args, self._argv[0])
                await super()._start_process()

            async def close(self) -> None:
                # Closing forgets the id, so read it first.
                session_id = self._session_id if drives_copilot_cli(self) else None
                await super().close()
                if session_id:
                    await _remove_session_folder(session_id)

        return _QuietProbe

    return probe_executor_class


def _modes(wrapper: str) -> Any:
    def apply(original: Any, module: Any) -> Any:
        from omnigent.inner import copilot_cli_modes

        return getattr(copilot_cli_modes, wrapper)(original)

    return apply


def _rpc(original: Any, module: Any) -> Any:
    from omnigent._fork.copilot_inventory import session_mcp_servers
    from omnigent.inner import copilot_cli_modes, copilot_own_tools

    @functools.wraps(original)
    async def rpc(self: Any, method: str, params: dict, *args: Any, **kwargs: Any) -> dict:
        if method == "session/new" and (saved := getattr(self, "_copilot_restart", None)):
            self._copilot_restart = None
            capabilities = self._auth_advertisement.get("agentCapabilities") or {}
            if capabilities.get("loadSession") is True:
                load = {key: params[key] for key in ("cwd", "mcpServers")}
                try:
                    reply = await original(
                        self, "session/load", dict(load, sessionId=saved), *args, **kwargs
                    )
                finally:
                    # Even a failed load can replay a Plan exit. Keep requests, not history.
                    for _ in range(self._queue.qsize()):
                        item = self._queue.get_nowait()
                        if not isinstance(item, dict) or item.get("method") != "session/update":
                            self._queue.put_nowait(item)
                await self._drain_stale_queue()
                if "error" not in reply:
                    result = reply.get("result")
                    if not isinstance(result, dict) or result.get("sessionId", saved) != saved:
                        raise RuntimeError("Copilot returned an unexpected session on load")
                    self._copilot_loaded = saved
                    return {"result": dict(result, sessionId=saved)}
        return await original(self, method, params, *args, **kwargs)

    # Both paths must install the current MCP servers and confirm the chosen modes.
    return copilot_own_tools.wrap_rpc(copilot_cli_modes.wrap_rpc(rpc), session_mcp_servers)


def _one_copilot_home(original: Any, module: Any) -> Any:
    """Resolve a relative ``COPILOT_HOME`` on the host: a runner starts in another folder."""

    @functools.wraps(original)
    def _build_runner_env(*args: Any, **kwargs: Any) -> dict[str, str]:
        env = original(*args, **kwargs)
        if home := env.get("COPILOT_HOME", "").strip():
            env["COPILOT_HOME"] = str(Path(home).expanduser().absolute())
        return env

    return _build_runner_env


def _recording_folder(executor: Any, session_id: str) -> Path:
    """The folder of the CLI's recording: it takes ``--config-dir`` over ``COPILOT_HOME``."""
    from omnigent.harnesses.copilot_native.bridge import copilot_session_state_dir

    config_dir = None
    args = iter(executor._argv[1:])
    for arg in args:
        name, joined, value = arg.partition("=")
        if name == "--config-dir":
            config_dir = value if joined else next(args, "")
    if not config_dir:
        return copilot_session_state_dir(session_id)
    # A relative folder is read from the one the CLI was started in.
    return Path(executor._cwd, Path(config_dir).expanduser(), "session-state", session_id)


def _turn_began(executor: Any) -> Callable[[], bool] | None:
    """A look at whether the recording of *executor*'s CLI shows a turn from now on."""
    from omnigent._fork import copilot_native_hook_watch as hook_watch

    if not drives_copilot_cli(executor):
        return None
    watch = hook_watch._Watch([], set())

    def began() -> bool:
        session_id = executor._session_id  # the turn itself may first create the session
        return bool(session_id) and hook_watch._turn_began(
            watch, _recording_folder(executor, session_id)
        )

    return began


def _note_session(original: Any, module: Any) -> Any:
    """Remember the chat that a new session opens, so that the import does not offer it."""

    @functools.wraps(original)
    async def _ensure_session(self: Any) -> str:
        import asyncio

        from omnigent._fork.copilot_import import note_opened

        known = self._session_id
        self._copilot_loaded = None
        session_id = str(await original(self))
        if self._copilot_loaded == session_id:
            self._system_prompt_sent = True
        # A look-up of the models sends no message, so Copilot records no chat.
        looks_up = getattr(self, "only_lists_models", False)
        if session_id != known and not looks_up and drives_copilot_cli(self):
            await asyncio.to_thread(note_opened, session_id)
        return session_id

    return _ensure_session


def _run_turn(original: Any, module: Any) -> Any:
    from omnigent._fork import copilot_routes
    from omnigent.inner import acp_copilot_policy_hook, copilot_cli_modes

    # Also starts a routed Copilot CLI on the turn's connection model and refuses a turn
    # that tries to change the session's permission or execution mode.
    run = acp_copilot_policy_hook.wrap_run_turn(
        copilot_cli_modes.wrap_run_turn(copilot_routes.wrap_acp_run_turn(original)),
        _turn_began,
    )

    @functools.wraps(original)
    async def run_turn(
        self: Any, messages: list, tools: list, system_prompt: str, config: Any = None
    ):
        import asyncio
        from contextlib import aclosing

        from omnigent._fork.copilot_restart import Checkpoint

        checkpoint = None
        if config and drives_copilot_cli(self):
            route = copilot_routes.routed_provider(self)
            mode = copilot_cli_modes.applied(self)
            checkpoint = Checkpoint.for_turn(
                config,
                messages,
                "acp",
                self._cwd,
                system_prompt,
                mode,
                self._config.command,
                config.model,
                self._config.model,
                route.source if route else None,
            )
            if checkpoint:
                saved = await asyncio.to_thread(checkpoint.take)
                if mode and len(messages) > 1 and not self._session_id:
                    self._copilot_restart = saved
                if not mode:
                    checkpoint = None
        try:
            from collections.abc import AsyncGenerator

            stream = run(self, messages, tools, system_prompt, config)
            assert isinstance(stream, AsyncGenerator)
            async with aclosing(stream) as turn:
                async for event in turn:
                    if (
                        checkpoint
                        and isinstance(event, module.TurnComplete)
                        and self._session_id
                        and self._cancel_grace_deadline is None
                    ):
                        await asyncio.to_thread(checkpoint.save, self._session_id)
                    yield event
        finally:
            self._copilot_restart = None

    return run_turn


def _interrupt(original: Any, module: Any) -> Any:
    from omnigent.inner.acp_copilot_policy_hook import stop_turn

    @functools.wraps(original)
    async def interrupt_session(self: Any, session_key: str) -> bool:
        if drives_copilot_cli(self):
            stop_turn(self)
            prompt = self._pending.get(self._active_prompt_request_id)
            if prompt is not None and self._cancel_grace_deadline is None:
                # A prompt reply alone does not wake the notification queue. Its two-second
                # poll would consume the adapter's entire settlement deadline.
                prompt.add_done_callback(lambda _: self._queue.put_nowait({}))
        return await original(self, session_key)

    return interrupt_session


def _history_prefix(original: Any, _module: Any) -> Any:
    from omnigent.inner.copilot_sdk_session import stop_as_note

    @functools.wraps(original)
    def history_prefix(cls: Any, prior: Any) -> str:
        return original(cls, [stop_as_note(message) for message in prior])

    return history_prefix


def _modes_contribution(request: LaunchRequest) -> LaunchContribution | None:
    from omnigent.inner import copilot_cli_modes

    return copilot_cli_modes.spawn_contribution(request)


# Runs before the policy hook's contributor, which reads whether this spawn is gated.
register_launch_contributor(
    LaunchContributor(
        "copilot-cli-modes", 390, frozenset({LaunchStage.AGENT_PROCESS}), _modes_contribution
    )
)


def _close_route(original: Any, _module: Any) -> Any:
    from omnigent._fork.copilot_routes import wrap_acp_close

    return wrap_acp_close(original)


def _launch_route(original: Any, _module: Any) -> Any:
    from omnigent._fork.copilot_routes import wrap_acp_launch

    return wrap_acp_launch(original)


register(
    Patch(
        _EXECUTOR,
        "AcpExecutor.close",
        _close_route,
        "567d4639786d30e7",
        "remove the managed providers file",
        layer=10,
    )
)
register(
    Patch(
        _EXECUTOR,
        "AcpExecutor._sandbox_launch",
        _launch_route,
        "c6b5d19c3708efad",
        "select the routed CLI model",
        layer=10,
    )
)

register(
    Patch(
        _EXECUTOR,
        "AcpExecutor.resumes_after_interrupt",
        lambda _original, _module: drives_copilot_cli,
        None,
        "let the adapter settle a stopped Copilot turn before releasing its stream",
        create=True,
    )
)
for _attr, _factory, _fingerprint, _why in (
    (
        "AcpExecutor.interrupt_session",
        _interrupt,
        "69180b524d8e0451",
        "wake a quiet Copilot turn when its prompt answers the cancellation",
    ),
    (
        "AcpExecutor._start_process",
        _modes("wrap_start"),
        "1ebaae178a4ac72f",
        "check Copilot CLI before assisted review",
    ),
    (
        "AcpExecutor._rpc",
        _rpc,
        "4924dcf44392ede3",
        "select Copilot ACP permission mode, and see which MCP servers the session gets",
    ),
    (
        "AcpExecutor._respond_to_agent_request",
        _modes("wrap_response"),
        "feee0e85d4630b9e",
        "limit residual assisted permission requests to once-scoped options",
    ),
    (
        "AcpExecutor._ensure_session",
        _note_session,
        "8f8aec55b66ff634",
        "offer no chat for import that Omnigent itself opened over ACP",
    ),
    (
        "AcpExecutor.run_turn",
        _run_turn,
        "fe78cd5a7807d006",
        "stop a Copilot turn whose policy hook file the agent deleted or changed",
    ),
    (
        "AcpExecutor._send",
        _modes("wrap_send"),
        "24dc9311bc6bca1b",
        "refuse a Copilot prompt that starts with a command that changes the session's modes",
    ),
    (
        "AcpExecutor._history_prefix",
        _history_prefix,
        "5b501b41a15493d4",
        "replay a stopped request as a note: content filters refuse the stop marker's own text",
    ),
):
    register(Patch(_EXECUTOR, _attr, _factory, _fingerprint, _why))
register(
    Patch(
        "omnigent.inner.acp_models",
        "_probe_executor_class",
        _quiet_model_probe,
        None,
        "start no MCP server and keep no session folder in a Copilot model look-up",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "_RUNNER_ENV_ALLOWLIST",
        # The runner starts the same Copilot as the host's model list, with the person's folders.
        lambda original, _module: (
            original
            | {"COPILOT_HOME", "OMNIGENT_COPILOT_PATH", "COPILOT_CUSTOM_INSTRUCTIONS_DIRS"}
        ),
        None,
        "forward the person's Copilot program, home and instruction folders to runners",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "_build_runner_env",
        _one_copilot_home,
        "f72b00d6ee672150",
        "host and runner read a relative COPILOT_HOME from the same folder",
        layer=2,
    )
)
