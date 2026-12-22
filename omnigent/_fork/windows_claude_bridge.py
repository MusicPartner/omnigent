"""Claude native bridge, status and hook wrappers, and the terminal's idle hold."""

# ruff: noqa: ARG001

from __future__ import annotations

import asyncio
import contextlib
import functools
import sys
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.runner.resource_registry import SessionResourceRegistry

_BRIDGE = "omnigent.harnesses.claude_native.bridge"
_RELAY = "ClaudeNativeToolRelay"


def note_turn_started(session_id: str) -> None:
    """Mark the turn open: a cold-started TUI reports idle before the message is pasted."""
    with contextlib.suppress(Exception):
        from omnigent._fork import claude_native_turn_end as turn_end
        from omnigent.harnesses.claude_native.bridge import (
            bridge_dir_for_conversation_id,
            read_transcript_path,
        )

        bridge_dir = bridge_dir_for_conversation_id(session_id)
        turn_end.note_prompt_submitted(
            str(bridge_dir),
            read_transcript_path(bridge_dir),
            cap=turn_end.ACCEPTED_PENDING_SECONDS,
        )


class ClaudeIdleHold:
    """Hold one Claude terminal's ``idle`` report until its transcript shows the turn ended.

    The pane also goes quiet between a tool result and the model's next request, and
    before a cold-started TUI has the first message pasted.
    """

    def __init__(
        self,
        registry: SessionResourceRegistry,
        session_id: str,
        loop: asyncio.AbstractEventLoop,
        resource_role: str | None,
        publish: Callable[..., None],
    ) -> None:
        self._registry = registry
        self._session_id = session_id
        self._loop = loop
        self._resource_role = resource_role
        self._publish = publish
        self._token = 0
        self._since: float | None = None

    def holds(
        self,
        status: str,
        blocked_on: str | None,
        observation: tuple[object, ...] | None,
        record_activity: bool,
        replay_activity_epoch: int | None,
    ) -> bool:
        """Return whether to drop this report; a held ``idle`` is published again later."""
        if status != "idle":
            self._token += 1
            self._since = None
            return False
        from omnigent.runner.resource_registry import CLAUDE_NATIVE_TERMINAL_ROLE

        if replay_activity_epoch is not None or self._resource_role != CLAUDE_NATIVE_TERMINAL_ROLE:
            return False
        return self._still_working(blocked_on, observation, submit_only=not record_activity)

    def _still_working(
        self,
        blocked_on: str | None,
        observation: tuple[object, ...] | None,
        *,
        submit_only: bool,
    ) -> bool:
        from omnigent._fork import claude_native_turn_end as turn_end
        from omnigent.harnesses.claude_native.bridge import (
            bridge_dir_for_conversation_id,
            read_transcript_path,
        )

        now = time.monotonic()
        since = self._since
        if not self._registry.session_turn_is_active(self._session_id) or (
            since is not None and now - since >= turn_end.MAX_HOLD_SECONDS
        ):
            self._since = None
            return False
        try:
            bridge_dir = bridge_dir_for_conversation_id(self._session_id)
            transcript = read_transcript_path(bridge_dir)
            holding = (
                turn_end.prompt_submit_pending(str(bridge_dir), transcript)
                if submit_only
                else turn_end.should_hold_idle(transcript, submit_key=str(bridge_dir))
            )
        except Exception:  # noqa: BLE001 - unreadable evidence never holds the status
            holding = False
        if not holding:
            self._since = None
            return False
        if since is None:
            self._since = now
        token = self._token

        def recheck() -> None:
            if self._token == token:
                self._publish("idle", blocked_on, record_activity=True, observation=observation)

        self._loop.call_soon_threadsafe(self._loop.call_later, 0.5, recheck)
        return True


def _lifecycle_read(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def wrapper(path: Any) -> Any:
        if getattr(module.os, "O_NOFOLLOW", None) is None:
            from omnigent.harnesses.claude_native import windows_lifecycle

            return windows_lifecycle.read_lifecycle_record(path, module._MAX_BYTES)
        return original(path)

    return wrapper


def _pin_runner_tmpdir(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if module.IS_WINDOWS:
            return args[0] if args else kwargs["command"]
        return original(*args, **kwargs)

    return wrapper


def _build_hook_settings(original: Callable[..., Any], module: Any) -> Any:
    import inspect

    signature = inspect.signature(original)

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        settings = original(*args, **kwargs)
        if not module.IS_WINDOWS:
            return settings
        from omnigent.harnesses.claude_native import windows_bridge

        arguments = signature.bind(*args, **kwargs).arguments
        return windows_bridge.hook_settings(
            settings,
            python=arguments.get("python_executable") or sys.executable,
            bridge_dir=arguments["bridge_dir"],
        )

    return wrapper


def _write_tmux_target(original: Callable[..., Any], module: Any) -> Any:
    import inspect

    signature = inspect.signature(original)

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        from omnigent.harnesses.claude_native import windows_bridge

        # A replacement pane must prove readiness again before recovery code is
        # allowed to send Escape at a composer-less screen.
        bridge_dir = signature.bind(*args, **kwargs).arguments["bridge_dir"]
        module._ensure_secure_dir(bridge_dir)
        with contextlib.suppress(OSError):
            (bridge_dir / windows_bridge.PROMPT_READY_FILE).unlink(missing_ok=True)
        return original(*args, **kwargs)

    return wrapper


def _absolute_syntactic_path(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def wrapper(path: Any) -> Any:
        result = original(path)
        if not module.IS_WINDOWS:
            return result
        from omnigent.harnesses.claude_native import windows_bridge

        return type(result)(windows_bridge.long_path(str(result)))

    return wrapper


def _relay_init(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        result = original(self, *args, **kwargs)
        self._relay_token = self._relay_info.get("token")
        return result

    return wrapper


def _relay_close(original: Callable[..., Any], module: Any) -> Any:
    @functools.wraps(original)
    def wrapper(self: Any) -> Any:
        # URL equality alone is insufficient when an OS reuses a port after a
        # relay restart; the per-relay token is the ownership identity.
        advertised = module._read_json_file(self._bridge_dir / module._TOOL_RELAY_FILE)
        if advertised.get("token") == self._relay_token:
            return original(self)
        saved = self._advertised_url
        self._advertised_url = object()  # never equals the file's url: no unlink
        try:
            return original(self)
        finally:
            self._advertised_url = saved

    return wrapper


def _prompt_ready_file(original: Any, module: Any) -> Any:
    from omnigent.harnesses.claude_native import windows_bridge

    return windows_bridge.PROMPT_READY_FILE


def _prepare_prompt(original: Any, module: Any) -> Any:
    from omnigent.harnesses.claude_native import windows_bridge

    return windows_bridge.prepare_prompt_for_injection


def _turn_mark(original: Callable[..., Any], module: Any) -> Any:
    from omnigent._fork import claude_native_turn_end

    return claude_native_turn_end.wrap_paste_and_submit(original, module)


def _first_ready_wait(original: Callable[..., Any], module: Any) -> Any:
    from omnigent.harnesses.claude_native import windows_bridge

    return windows_bridge.wrap_reclaim_and_wait_for_prompt(original, module)


def _trust_answering_capture(original: Callable[..., Any], module: Any) -> Any:
    from omnigent.harnesses.claude_native import windows_bridge

    return windows_bridge.wrap_capture_pane(original, module)


def _slash_command_allows_trust(original: Callable[..., Any], module: Any) -> Any:
    from omnigent.harnesses.claude_native import windows_bridge

    return windows_bridge.wrap_allow_workspace_trust(original)


def _pane_exit_status(original: Callable[..., Any], module: Any) -> Any:
    from omnigent.harnesses.claude_native import windows_bridge

    return windows_bridge.wrap_claude_pane_state(original, module)


def _bridge_http_server(original: Any, module: Any) -> Any:
    from omnigent.harnesses.claude_native import windows_bridge

    return windows_bridge.BridgeHTTPServer


register(
    Patch(
        _BRIDGE,
        "_pin_runner_tmpdir",
        _pin_runner_tmpdir,
        "234fbf7da2e83fa9",
        "Windows commands carry no POSIX env prefix",
    )
)
register(
    Patch(
        _BRIDGE,
        "build_hook_settings",
        _build_hook_settings,
        "71012326cd1f9715",
        "rewrite POSIX hook commands for native Windows",
    )
)
register(
    Patch(
        _BRIDGE,
        "write_tmux_target",
        _write_tmux_target,
        "764be8cdfa3adc72",
        "a replacement pane must prove prompt readiness again",
    )
)
register(
    Patch(
        _BRIDGE,
        f"{_RELAY}.__init__",
        _relay_init,
        "7d001f6f9a6d6e9c",
        "remember the relay token that identifies this relay",
    )
)
register(
    Patch(
        _BRIDGE,
        f"{_RELAY}.close",
        _relay_close,
        "2c1f53682950de4d",
        "unlink the relay file only when url and token both match",
    )
)
register(
    Patch(
        _BRIDGE,
        "_PROMPT_READY_FILE",
        _prompt_ready_file,
        None,
        "expose the prompt-ready marker name",
        create=True,
    )
)
register(
    Patch(
        _BRIDGE,
        "_prepare_prompt_for_injection",
        _prepare_prompt,
        None,
        "expose the first-delivery prompt preparation",
        create=True,
    )
)
register(
    Patch(
        _BRIDGE,
        "_paste_and_submit",
        _turn_mark,
        "a610da5cdd5c97d2",
        "hold idle reports until the transcript shows the delivered prompt",
    )
)
register(
    Patch(
        _BRIDGE,
        "_reclaim_and_wait_for_prompt",
        _first_ready_wait,
        "f9c57881e124e315",
        "a terminal's first message or slash command waits for the prompt, answering trust",
    )
)
register(
    Patch(
        _BRIDGE,
        "_capture_pane",
        _trust_answering_capture,
        "55f270e402c04060",
        "answer the workspace-trust dialog during a first readiness wait",
    )
)
register(
    Patch(
        _BRIDGE,
        "inject_slash_command",
        _slash_command_allows_trust,
        None,
        "a slash command may answer the workspace-trust dialog on a fresh terminal",
    )
)
register(
    Patch(
        _BRIDGE,
        "ThreadingHTTPServer",
        _bridge_http_server,
        None,
        "bridge HTTP servers bind exclusively on Windows",
    )
)
register(
    Patch(
        _BRIDGE,
        "_absolute_syntactic_path",
        _absolute_syntactic_path,
        "4ea5ab7cd29b8de9",
        "expand 8.3 short names so a bridge dir and its root compare in one spelling",
    )
)
register(
    Patch(
        "omnigent.harnesses.claude_native.lifecycle",
        "_read",
        _lifecycle_read,
        "415726059cda2dd5",
        "read hook lifecycle evidence without O_NOFOLLOW or POSIX owners",
    )
)


def _atomic_write_user_json(original: Callable[..., Any], module: Any) -> Any:
    from omnigent import windows_file_locks

    return windows_file_locks.wrap_atomic_write_user_json(original)


register(
    Patch(
        _BRIDGE,
        "_atomic_write_user_json",
        _atomic_write_user_json,
        "be2c2d321d342ebe",
        "retry the ~/.claude.json replace while another process holds the file",
    )
)


def _retry_sharing_violation(original: Callable[..., Any], module: Any) -> Any:
    from omnigent import windows_file_locks

    return windows_file_locks.wrap_retry_on_sharing_violation(original)


register(
    Patch(
        _BRIDGE,
        "_read_json_file",
        _retry_sharing_violation,
        "2202aab64a4d0f50",
        "retry a bridge state read that lands while another process replaces the file",
    )
)
register(
    Patch(
        _BRIDGE,
        "_write_private_file",
        _retry_sharing_violation,
        "99eb418693ba05ff",
        "retry a bridge state replace while another process holds the file open",
    )
)


def _ensure_workspace_trusted(original: Callable[..., Any], module: Any) -> Any:
    from omnigent import windows_file_locks

    return windows_file_locks.wrap_ensure_claude_workspace_trusted(module, original)


register(
    Patch(
        _BRIDGE,
        "ensure_claude_workspace_trusted",
        _ensure_workspace_trusted,
        "c176d5c808107768",
        "serialise trust writes so concurrent starts keep every --add-dir entry",
    )
)


def _wait_for_prompt_ready(original: Callable[..., Any], module: Any) -> Any:
    from omnigent.harnesses.claude_native.panel_diagnostics import wrap_wait_for_prompt_ready

    return wrap_wait_for_prompt_ready(original, module)


register(
    Patch(
        _BRIDGE,
        "_wait_for_claude_prompt_ready",
        _wait_for_prompt_ready,
        "771fa71d41abbdcc",
        "log the screen when a panel keeps covering the input box",
    )
)

_CALLER_SETTINGS = "omnigent.harnesses.claude_native.caller_settings"


def _read_caller_settings(original: Callable[..., Any], module: Any) -> Any:
    from omnigent.harnesses.claude_native import windows_caller_settings

    return windows_caller_settings.wrap_read_caller_settings(original)


def _merge_caller_settings(original: Callable[..., Any], module: Any) -> Any:
    from omnigent.harnesses.claude_native import windows_caller_settings

    return windows_caller_settings.wrap_merge_caller_settings(original)


register(
    Patch(
        _CALLER_SETTINGS,
        "_read_caller_settings",
        _read_caller_settings,
        "cbe173673f9c6b1e",
        "read the bridge's settings without O_NOFOLLOW, refusing a link by path",
    )
)
register(
    Patch(
        _CALLER_SETTINGS,
        "_merge_caller_settings",
        _merge_caller_settings,
        "61baa5cffd1f481f",
        "a caller's chained statusLine takes the Windows form of the capture shim",
    )
)
register(
    Patch(
        _BRIDGE,
        "_claude_pane_state",
        _pane_exit_status,
        "459afccdb70b1e0e",
        "report no exit status for a dead pane: psmux's field is a placeholder",
    )
)
