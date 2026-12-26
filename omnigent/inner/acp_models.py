"""Model list for ``acp:<slug>`` agents in the launch picker (fork feature).

Upstream candidate: the host answers "model options" for a configured ACP agent
by starting it briefly, running ``initialize`` + ``session/new`` through the
executor's own handshake, and reading the models the agent advertises (the
``models`` catalog or a ``model`` config option). Rows are cached in the model
catalog store keyed by the harness key, the agent command and program, and the
signed-in user where the caller knows it (never secrets).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import tempfile
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from omnigent._platform import IS_WINDOWS

if TYPE_CHECKING:
    from omnigent.inner.acp_executor import AcpAgentConfig

_logger = logging.getLogger(__name__)

ACP_PREFIX = "acp:"
# Catalog file names cannot carry the colon of the harness key; the fingerprint holds the slug.
CATALOG_KEY = "acp"
LIST_MODELS_TIMEOUT_S = 30.0
# A failed probe is answered from memory for this long; a changed command probes at once.
FAILURE_RETRY_AFTER_S = 60.0
_recent_failures: dict[str, float] = {}


def _row(model_id: str, name: object, *, is_default: bool) -> dict[str, object]:
    row: dict[str, object] = {
        "id": model_id,
        "model": model_id,
        "displayName": name if isinstance(name, str) and name else model_id,
    }
    if is_default:
        row["isDefault"] = True
    return row


def _catalog_rows(models: object) -> list[dict[str, object]]:
    """Rows from a ``session/new`` ``models`` object (``availableModels``/``currentModelId``)."""
    if not isinstance(models, dict):
        return []
    current = models.get("currentModelId")
    rows: list[dict[str, object]] = []
    available = models.get("availableModels")
    for entry in available if isinstance(available, list) else []:
        model_id = entry.get("modelId") if isinstance(entry, dict) else None
        if isinstance(model_id, str) and model_id:
            rows.append(_row(model_id, entry.get("name"), is_default=model_id == current))
    return rows


def _option_values(option: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a select option's choices, which may be grouped."""
    values: list[dict[str, Any]] = []
    for choice in option.get("options") or []:
        if not isinstance(choice, dict):
            continue
        nested = choice.get("options")
        if isinstance(nested, list):
            values.extend(item for item in nested if isinstance(item, dict))
        else:
            values.append(choice)
    return values


def _config_option_rows(options: object) -> list[dict[str, object]]:
    """Rows from the ``model`` session config option, mirroring the executor's pick rule."""
    if not isinstance(options, list):
        return []
    model_option: dict[str, Any] | None = None
    for option in options:
        if not isinstance(option, dict) or not isinstance(option.get("id"), str):
            continue
        if option["id"] == "model":
            model_option = option
            break
        if model_option is None and option.get("category") == "model":
            model_option = option
    if model_option is None:
        return []
    current = model_option.get("currentValue")
    rows: list[dict[str, object]] = []
    for value in _option_values(model_option):
        model_id = value.get("value")
        if isinstance(model_id, str) and model_id:
            rows.append(_row(model_id, value.get("name"), is_default=model_id == current))
    return rows


def _probe_executor_class() -> type:
    from omnigent.inner.acp_executor import AcpExecutor

    class _ProbeExecutor(AcpExecutor):
        """Executor that keeps the raw model advertisement from ``session/new``."""

        # Sends no prompt, so there is no tool call to ask a policy about.
        only_lists_models = True
        raw_models: object = None
        raw_options: object = None

        def _note_session_models(self, models: object) -> None:
            self.raw_models = models
            super()._note_session_models(models)

        def _note_config_options(self, options: object) -> str | None:
            if self.raw_options is None and isinstance(options, list):
                self.raw_options = options
            return super()._note_config_options(options)

    return _ProbeExecutor


def _advertised_rows(executor: Any) -> list[dict[str, object]]:
    return _catalog_rows(executor.raw_models) or _config_option_rows(executor.raw_options)


async def _probe(config: Any) -> list[dict[str, object]]:
    """Start the agent, handshake, read the advertised models and always tear it down."""
    with tempfile.TemporaryDirectory(
        prefix="omnigent-acp-models-", ignore_cleanup_errors=True
    ) as scratch:
        executor = _probe_executor_class()(config, cwd=scratch)
        try:
            await executor._start_process()
            await executor._ensure_initialized()
            await executor._ensure_session()
            rows = _advertised_rows(executor)
            # Some agents list an id once per provider; the picker needs unique ids.
            return list({str(row["id"]): row for row in reversed(rows)}.values())[::-1]
        finally:
            await executor.close()


def _agent_config(harness: str) -> Any | None:
    """Launch spec for ``acp:<slug>`` as the harness builds it, minus the Omnigent MCP relay."""
    from omnigent.inner.acp_executor import AcpAgentConfig
    from omnigent.onboarding.acp_auth import resolve_acp_agent

    slug = harness.removeprefix(ACP_PREFIX)
    agent = resolve_acp_agent(slug) if slug else None
    if agent is None:
        return None
    return AcpAgentConfig(
        command=agent.command,
        name=agent.name,
        session_id_mode=agent.session_id_mode,
        omnigent_mcp=False,
        env_passthrough=agent.env_passthrough,
    )


def _program(command: str) -> tuple[str, int, int] | None:
    """The program *command* starts: an update can bring other models."""
    from omnigent.models.model_catalog_store import binary_identity
    from omnigent.native.shell import split_command

    argv = split_command(command, windows=IS_WINDOWS)
    return binary_identity(argv[0] if argv else None)


async def acp_model_rows(
    harness: str, config: AcpAgentConfig | None = None, *, user: str | None = None
) -> list[dict[str, object]] | None:
    """Return the model rows an ``acp:<slug>`` agent advertises, or ``None``.

    *config* is started instead of the agent that *harness* names. *user* is the signed-in
    user, whose list is kept apart from another user's.
    """
    from omnigent.models import model_catalog_store

    fingerprint: str | None = None
    try:
        config = config or _agent_config(harness)
        if config is None:
            return None
        fingerprint = model_catalog_store.fingerprint_of(
            harness,
            config.command,
            config.env_passthrough,
            await asyncio.to_thread(_program, config.command),
            user,
        )
        failed_at = _recent_failures.get(fingerprint)
        if failed_at is not None and time.monotonic() - failed_at < FAILURE_RETRY_AFTER_S:
            return None

        async def resolve() -> list[dict[str, Any]] | None:
            rows = await asyncio.wait_for(_probe(config), timeout=LIST_MODELS_TIMEOUT_S)
            return list(rows) if rows else None

        rows = await model_catalog_store.ensure_catalog(CATALOG_KEY, fingerprint, resolve)
    except Exception:  # no list, never a crash
        _logger.warning("ACP model list unavailable for %s", harness, exc_info=True)
        if fingerprint is not None:
            _recent_failures[fingerprint] = time.monotonic()
        return None
    if fingerprint is not None:
        _recent_failures.pop(fingerprint, None)
    return list(rows) if rows else None


def wrap_handle_model_options(original: Callable[..., Awaitable[Any]]) -> Callable[..., Any]:
    """Answer ``acp:<slug>`` model options from the agent's own advertisement."""

    @functools.wraps(original)
    async def wrapper(self: Any, frame: Any) -> Any:
        harness = frame.harness
        if isinstance(harness, str) and harness.startswith(ACP_PREFIX):
            from omnigent.host.connect import HostModelOptionsResultFrame

            rows = await acp_model_rows(harness)
            if rows:
                return HostModelOptionsResultFrame(
                    request_id=frame.request_id,
                    status="ok",
                    models=rows,
                    routable_models=[str(row["id"]) for row in rows],
                )
        return await original(self, frame)

    return wrapper
