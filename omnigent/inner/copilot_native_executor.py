"""Executor that bridges Omnigent web-chat turns into the native Copilot TUI.

It does not launch ``copilot`` — the ``omnigent copilot`` wrapper already
launched the interactive ``copilot`` TUI in the session terminal. Each web-UI
turn is delivered via tmux bracketed paste into that pane (see
:func:`omnigent.harnesses.copilot_native.bridge.inject_user_message`), so the
message appears in the running TUI (and, since the web UI embeds the pane, in
both surfaces). Output is terminal-originated; the embedded terminal renders it
live and :mod:`omnigent.harnesses.copilot_native.forwarder` mirrors copilot's
``events.jsonl`` back into the conversation.

Mirrors :mod:`omnigent.inner.goose_native_executor` (same send-keys model);
qwen-native differs only in transport (file append vs paste). See
``docs/COPILOT_NATIVE_DESIGN.md``.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path

from omnigent.harnesses.copilot_native.bridge import (
    BRIDGE_DIR_ENV_VAR,
    inject_user_message,
    wait_for_ready,
)
from omnigent.inner.executor import (
    EnqueuedContent,
    Executor,
    ExecutorConfig,
    ExecutorError,
    ExecutorEvent,
    Message,
    ToolSpec,
    TurnComplete,
    describe_exception,
)


class CopilotNativeExecutor(Executor):
    """Harness-side executor for ``omnigent copilot`` web-UI turns.

    Pastes each web-UI message into the running copilot TUI's composer and
    submits. Does not stream output (the embedded terminal shows it, and the
    forwarder mirrors the events stream); accepts mid-turn steering.

    :param bridge_dir: Optional bridge dir override; ``None`` reads
        :data:`BRIDGE_DIR_ENV_VAR` from the harness spawn env.
    """

    def __init__(self, bridge_dir: Path | None = None) -> None:
        self._bridge_dir = bridge_dir or _bridge_dir_from_env()
        # Serializes pane injections: run_turn (initiating message) and
        # enqueue_session_message (steering) run concurrently against one
        # cached executor, and two pastes must never interleave.
        self._inject_lock = asyncio.Lock()
        # Latched once the composer is confirmed up (see _ensure_ready).
        # Guards the boot race where the first turn fires while copilot is
        # still starting (or showing the folder-trust dialog).
        self._ready = False

    async def _ensure_ready(self) -> None:
        """Require a ready composer before the first paste; recheck after a timeout."""
        if self._ready:
            return
        if not await asyncio.to_thread(wait_for_ready, self._bridge_dir):
            from omnigent._fork.copilot_native_hook_watch import refusal

            reason = await asyncio.to_thread(refusal, self._bridge_dir)
            raise RuntimeError(
                "Your message was not sent: "
                + (
                    reason
                    or "GitHub Copilot's terminal did not become ready. "
                    "Open the terminal, then resend once the input box is ready."
                )
            )
        self._ready = True

    def supports_streaming(self) -> bool:
        """:returns: ``False`` — output is shown by the embedded terminal, not this executor."""
        return False

    def supports_live_message_queue(self) -> bool:
        """:returns: ``True`` — messages can be injected mid-turn (steering)."""
        return True

    async def enqueue_session_message(self, session_key: str, content: EnqueuedContent) -> bool:
        """Inject a live steering message into the copilot TUI composer."""
        del session_key
        text = _content_to_text(content, self._bridge_dir)
        if not text:
            return False
        try:
            await self._ensure_ready()
            async with self._inject_lock:
                await asyncio.to_thread(inject_user_message, self._bridge_dir, content=text)
        except RuntimeError:
            return False
        return True

    async def run_turn(
        self,
        messages: list[Message],
        tools: list[ToolSpec],
        system_prompt: str,
        config: ExecutorConfig | None = None,
    ) -> AsyncIterator[ExecutorEvent]:
        """Inject the latest web-UI user message into the copilot TUI composer."""
        del tools, system_prompt, config
        text = _latest_user_text(messages, self._bridge_dir)
        if not text:
            yield ExecutorError(message="copilot native turn had no user text to send")
            return
        try:
            await self._ensure_ready()
        except RuntimeError as exc:
            yield ExecutorError(message=str(exc), preserve_session=True, undelivered=True)
            return
        try:
            async with self._inject_lock:
                await asyncio.to_thread(inject_user_message, self._bridge_dir, content=text)
        except RuntimeError as exc:
            yield ExecutorError(message=describe_exception(exc))
            return
        yield TurnComplete(response=None)


def _bridge_dir_from_env() -> Path:
    """Resolve the copilot-native bridge dir from the harness spawn env."""
    raw = os.environ.get(BRIDGE_DIR_ENV_VAR, "").strip()
    if not raw:
        raise RuntimeError(f"{BRIDGE_DIR_ENV_VAR} is required for the copilot-native harness")
    return Path(raw)


def _latest_user_text(messages: list[Message], bridge_dir: Path) -> str:
    """Return the latest user message's text (attachments materialized to disk)."""
    for message in reversed(messages):
        if message.get("role") == "user":
            return _content_to_text(message.get("content"), bridge_dir)
    return ""


def _content_to_text(content: EnqueuedContent, bridge_dir: Path) -> str:
    """Normalize executor content into text the copilot TUI receives.

    Text blocks are extracted directly. Image/file blocks carrying a base64 data
    URI are materialized to the bridge dir and referenced by absolute path
    (``[Attached: <path>]``) so copilot can open them with its tools — otherwise
    web-UI attachments are silently dropped. Mirrors goose-/qwen-native.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        from omnigent._fork.copilot_pictures import reference_line

        attachment_lines: list[str] = []
        text_parts: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type", "")
            if block_type in ("input_text", "text"):
                text = block.get("text")
                if isinstance(text, str):
                    text_parts.append(text)
            elif block_type in ("input_image", "input_file"):
                attachment_lines.append(reference_line(block, bridge_dir))
        return "\n\n".join(attachment_lines + text_parts)
    return ""
