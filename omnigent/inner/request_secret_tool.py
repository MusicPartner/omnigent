"""Give SDK and ACP agents a ``request_secret`` tool that keeps the value out of the session.

An agent that needs an API key or token used to ask for it in chat, so the value
landed in the transcript, its items and the model's context. This tool shows a
password-field card instead, writes the answer to a file only this user can read,
and returns a result that names the variable and the file, never the value.

The CLIs behind SDK harnesses keep the environment they started with, so the
secret cannot become a variable of their shells mid-session; the result tells
the agent how to set the variable from the file in the command that needs it.
The file goes when the adapter shuts down. A process that was killed leaves it, and the
next process to store a secret removes it. While it exists, any process of the same user
can read it.

The adapter answers the call itself, in the harness process, through the same
``ctx.elicit`` path as the question card; the runner never dispatches it. The
elicitation params carry :data:`SECRET_PARAMS_KEY` so the server can keep the
answer out of its stored verdicts. Gated by the ``request_secret`` release flag.
Wired by :mod:`omnigent._fork.request_secret`.
"""

from __future__ import annotations

import atexit
import contextlib
import functools
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import uuid
import weakref
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

REQUEST_SECRET_TOOL = "request_secret"
# The extra on the elicitation params that marks the card as a secret prompt.
SECRET_PARAMS_KEY = "request_secret"
# The single form field the card collects.
VALUE_FIELD = "value"

# Upper-case environment variable names; long enough for any real one.
_NAME_PATTERN = re.compile(r"[A-Z_][A-Z0-9_]{0,63}")
_PURPOSE_MAX_CHARS = 500

TOOL_SPEC: dict[str, Any] = {
    "name": REQUEST_SECRET_TOOL,
    "description": (
        "Ask the user for a secret such as an API key, token or password. The user types it "
        "into a hidden field; the value never appears in this conversation. Use this instead "
        "of asking the user to paste a secret in chat. The result names a file holding the "
        "value: set the environment variable from that file in the command that needs it, "
        "and never print, log or commit the value."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": (
                    "Environment variable name for the secret, upper case, e.g. EXAMPLE_API_KEY."
                ),
            },
            "purpose": {
                "type": "string",
                "description": "One sentence telling the user why the secret is needed.",
            },
        },
        "required": ["name", "purpose"],
    },
}


@functools.cache
def enabled() -> bool:
    """Whether ``request_secret`` applies here: the central value, else this process's flag.

    Cached for the process, so an enforced change applies at the next runner launch.
    """
    from omnigent._fork.central_settings import registry, state
    from omnigent.server.feature_flags import Feature, resolve_feature_flags

    local = resolve_feature_flags(os.environ).enabled(Feature.REQUEST_SECRET)
    return bool(
        registry.effective_value("request_secret", local, state.central_value("request_secret"))
    )


def is_secret_params(params: object) -> bool:
    """Whether elicitation *params* (a dict) belong to a ``request_secret`` card."""
    return isinstance(params, dict) and isinstance(params.get(SECRET_PARAMS_KEY), dict)


def with_tool_spec(schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add the tool to a turn's Omnigent tools while the flag is on.

    A turn without Omnigent tools gets none: the tool rides with them, so an
    executor that serves no Omnigent tools does not start serving one for it.
    """
    if not schemas or not enabled():
        return schemas
    kept = [schema for schema in schemas if schema.get("name") != REQUEST_SECRET_TOOL]
    if len(kept) != len(schemas):
        logger.warning("request_secret replaces a tool of the same name for this session")
    return [*kept, TOOL_SPEC]


# ── Secret files ──────────────────────────────────────

_ROOT_PREFIX = "omnigent-secrets-"
_root: Path | None = None
# The session folders each adapter wrote to; they go when it shuts down.
_adapter_folders: weakref.WeakKeyDictionary[Any, set[Path]] = weakref.WeakKeyDictionary()


def _secrets_root() -> Path:
    """This process's private secrets folder, removed when the process exits."""
    global _root
    if _root is None:
        from omnigent.native import owner_claim

        _remove_abandoned_roots()
        # mkdtemp makes it owner-only on POSIX; Windows temp folders are per user.
        root = Path(tempfile.mkdtemp(prefix=_ROOT_PREFIX))
        owner_claim.write_owner_claim(root)
        atexit.register(_remove_root, root)
        _root = root
    return _root


def _remove_root(root: Path) -> None:
    """Remove *root*, its owner claim last, so a locked secret is tried again later."""
    from omnigent.native.owner_claim import OWNER_PID_FILENAME

    with contextlib.suppress(OSError):
        for entry in root.iterdir():
            if entry.name != OWNER_PID_FILENAME:
                shutil.rmtree(entry, ignore_errors=True)
        if [entry.name for entry in root.iterdir()] == [OWNER_PID_FILENAME]:
            shutil.rmtree(root, ignore_errors=True)


def _remove_abandoned_roots() -> None:
    """Remove the roots of processes that are proven gone; keep any other."""
    from omnigent.inner.terminal import _process_alive
    from omnigent.native import owner_claim

    for root in Path(tempfile.gettempdir()).glob(f"{_ROOT_PREFIX}*"):
        if root.is_symlink() or root.is_junction():
            continue
        claim = owner_claim.read_owner_claim(root)
        if claim is not None and owner_claim.owner_is_gone(claim, process_alive=_process_alive):
            _remove_root(root)


def store_secret(session_key: str, name: str, value: str) -> Path:
    """Write *value* to a file only this user can read and return its path.

    :param session_key: The session the secret belongs to; each session gets its
        own folder, so two sessions asking for the same name do not share a file.
    :param name: The validated variable name, used as the file name.
    :param value: The secret.
    """
    folder = _secrets_root() / hashlib.sha256(session_key.encode()).hexdigest()[:16]
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / name
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
        handle.write(value)
    return path


def provided_message(name: str, path: Path) -> str:
    """The tool result for a provided secret: the variable and the file, never the value."""
    return (
        f"Secret provided as {name}. Its value is in the file {path}, readable only by this "
        f"user. Set {name} from that file in the command that needs it, for example "
        f"{name}=\"$(cat '{path}')\" in sh or $env:{name} = Get-Content -Raw '{path}' in "
        "PowerShell. Never print, log or commit the value."
    )


# ── The tool call ─────────────────────────────────────


def _arguments(args: dict[str, Any]) -> tuple[str, str] | str:
    """The call's ``(name, purpose)``, or the error the model should see."""
    name = args.get("name")
    purpose = args.get("purpose")
    if not isinstance(name, str) or not _NAME_PATTERN.fullmatch(name):
        return (
            "name must be an upper-case environment variable name of letters, digits and "
            "underscores, e.g. EXAMPLE_API_KEY"
        )
    if not isinstance(purpose, str) or not purpose.strip():
        return "purpose must say in one sentence why the secret is needed"
    return name, " ".join(purpose.split())[:_PURPOSE_MAX_CHARS]


def secret_card(name: str, purpose: str) -> Any:
    """The elicitation params for one secret: a single hidden text field."""
    from omnigent.server.schemas import ElicitationRequestParams

    return ElicitationRequestParams.model_validate(
        {
            "mode": "form",
            "message": f"The agent needs a secret: **{name}**",
            "requestedSchema": {
                "type": "object",
                "properties": {
                    VALUE_FIELD: {
                        "type": "string",
                        "title": name,
                        "description": purpose,
                        # JSON Schema's marker for a value that is sent and never shown back.
                        "writeOnly": True,
                    },
                },
                "required": [VALUE_FIELD],
            },
            "phase": "request_secret",
            "policy_name": "request_secret",
            "content_preview": f"{REQUEST_SECRET_TOOL}({name})",
            SECRET_PARAMS_KEY: {"name": name},
        }
    )


async def _outcome(adapter: Any, ctx: Any, args: dict[str, Any]) -> str:
    """Validate, check policy, show the card and store the answer; return the tool result."""
    parsed = _arguments(args)
    if isinstance(parsed, str):
        return f"request_secret was not shown: {parsed}"
    name, purpose = parsed
    try:
        verdict = await adapter._stable_policy_evaluator(
            "PHASE_TOOL_CALL", {"name": REQUEST_SECRET_TOOL, "arguments": args}
        )
    except Exception as exc:  # noqa: BLE001 - a tool call fails closed
        logger.warning("request_secret: policy evaluation failed: %s", type(exc).__name__)
        return "request_secret was blocked: policy check failed"
    if getattr(verdict, "action", None) == "POLICY_ACTION_DENY":
        reason = getattr(verdict, "reason", None) or "blocked by policy"
        return f"request_secret was blocked: {reason}"
    elicitation_id = f"elicit_{secrets.token_hex(16)}"
    result = await ctx.elicit(elicitation_id, secret_card(name, purpose))
    content = result.content if result.action == "accept" else None
    value = content.get(VALUE_FIELD) if isinstance(content, dict) else None
    if not isinstance(value, str) or not value:
        return f"The user did not provide {name}. Do not ask for it in chat."
    path = store_secret(str(ctx.session_id or adapter._session_key), name, value)
    _adapter_folders.setdefault(adapter, set()).add(path.parent)
    return provided_message(name, path)


def _correlated_call_id(adapter: Any, call_id: str | None) -> str:
    """Claim the call's ID the way the dispatch bridge does, so later calls stay paired."""
    if call_id:
        with contextlib.suppress(ValueError):
            adapter._pending_mcp_call_ids.remove(call_id)
        return call_id
    if adapter._pending_mcp_call_ids:
        return str(adapter._pending_mcp_call_ids.popleft())
    return f"call_{uuid.uuid4().hex[:12]}"


async def run_request_secret(
    adapter: Any, args: dict[str, Any], *, call_id: str | None
) -> dict[str, Any]:
    """Answer one ``request_secret`` call in the harness and record it in the transcript.

    The call and its result are emitted as completed items, like a dispatched
    tool's; the executor's own report of the call is suppressed.

    :param adapter: The :class:`ExecutorAdapter` that owns the turn.
    :param args: The tool input, e.g. ``{"name": "EXAMPLE_API_KEY", "purpose": "..."}``.
    :param call_id: The executor's call ID, or ``None`` when it has none.
    :returns: ``{"result": message}``; the message never carries the value.
    """
    from omnigent.runtime.tool_output import cap_tool_output
    from omnigent.server.schemas import OutputItemDoneEvent

    ctx = adapter._current_ctx
    if ctx is None:
        return {"error": "no active turn context for tool dispatch"}
    dispatch_call_id = _correlated_call_id(adapter, call_id)
    adapter._dispatched_call_ids.add(dispatch_call_id)
    arguments = json.dumps(args, ensure_ascii=False)
    output = await _outcome(adapter, ctx, args)
    for item in (
        {
            "id": f"fc_{uuid.uuid4().hex[:12]}",
            "type": "function_call",
            "status": "completed",
            "name": REQUEST_SECRET_TOOL,
            "arguments": arguments,
            "call_id": dispatch_call_id,
            "agent": adapter._current_agent or ctx.response_id,
        },
        {
            "id": f"fco_{uuid.uuid4().hex[:12]}",
            "type": "function_call_output",
            "call_id": dispatch_call_id,
            "output": cap_tool_output(output),
            "arguments": arguments,
            "status": "completed",
        },
    ):
        ctx.emit(OutputItemDoneEvent(type="response.output_item.done", item=item))
    return {"result": output}


ToolExecutor = Callable[..., Awaitable[dict[str, Any]]]


def wrap_stable_tool_executor(original: ToolExecutor) -> ToolExecutor:
    """Answer ``request_secret`` in the harness while the flag is on; dispatch the rest."""

    @functools.wraps(original)
    async def _stable_tool_executor(
        self: Any, tool_name: str, args: dict[str, Any], *, call_id: str | None = None
    ) -> dict[str, Any]:
        from omnigent.runtime.harnesses._executor_adapter import _strip_mcp_tool_prefix

        if _strip_mcp_tool_prefix(tool_name) == REQUEST_SECRET_TOOL and enabled():
            return await run_request_secret(self, args, call_id=call_id)
        return await original(self, tool_name, args, call_id=call_id)

    return _stable_tool_executor


def wrap_on_shutdown(
    original: Callable[[Any], Awaitable[None]],
) -> Callable[[Any], Awaitable[None]]:
    """Remove the adapter's secret files once its executor is closed."""

    @functools.wraps(original)
    async def on_shutdown(self: Any) -> None:
        try:
            await original(self)
        finally:
            for folder in _adapter_folders.pop(self, set()):
                shutil.rmtree(folder, ignore_errors=True)

    return on_shutdown


def wrap_normalize_tool_schemas(
    original: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
) -> Callable[[list[dict[str, Any]]], list[dict[str, Any]]]:
    """List the tool with a turn's Omnigent tools while the flag is on."""

    @functools.wraps(original)
    def _normalize_tool_schemas(schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return with_tool_spec(original(schemas))

    return _normalize_tool_schemas
