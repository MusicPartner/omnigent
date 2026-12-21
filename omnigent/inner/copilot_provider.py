"""A project's managed connection as a Copilot BYOK provider (fork feature).

The runner hands a Copilot harness process the connection in two environment
variables: :data:`PROVIDER_ENV` (gateway URL and models, JSON) and
:data:`KEY_ENV` (the key). The Copilot SDK takes them as its session
``provider``; the Copilot CLI agent (``copilot --acp``) takes them as its
``COPILOT_PROVIDER_*`` environment. Either then sends its model calls to the
gateway instead of GitHub Copilot.

The key leaves the harness process environment as soon as it is read, so the
Copilot CLI the SDK starts, and the commands its agent runs, do not inherit it.
The Copilot CLI agent does see it: ``COPILOT_PROVIDER_API_KEY`` is the only way
that CLI takes a provider key.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import logging
import os
from collections.abc import AsyncGenerator, Callable, Mapping, MutableMapping
from dataclasses import dataclass, field
from typing import Any

from omnigent.gateway_models import match_offered_model, vendor_family, wire_api_for
from omnigent.inner.executor import ExecutorConfig
from omnigent.inner.secret_env import remove_env_names, remove_env_prefix, set_env_values
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchRequest,
    env_replacement,
)

_logger = logging.getLogger(__name__)

PROVIDER_ENV = "OMNIGENT_COPILOT_PROVIDER"
KEY_ENV = "OMNIGENT_MANAGED_CONNECTION_KEY"

# Gateways behind managed connections speak the OpenAI API.
_PROVIDER_TYPE = "openai"
# The Copilot CLI reads these; any inherited value could redirect or override ours.
_CLI_PROVIDER_PREFIX = "COPILOT_PROVIDER_"
_CLI_PROVIDERS_CONFIG = "COPILOT_PROVIDERS_CONFIG"
# The harness reads these to build its Databricks gateway or model provider transport.
_TRANSPORT_ENVS = (
    "HARNESS_COPILOT_GATEWAY",
    "HARNESS_COPILOT_PROVIDER_BASE_URL",
    "HARNESS_COPILOT_PROVIDER_TYPE",
    "HARNESS_COPILOT_PROVIDER_AUTH_COMMAND",
    "HARNESS_COPILOT_PROVIDER_WIRE_API",
)
# Executor attributes: the model the next spawn should run, and the one the live agent runs.
_WANTED_MODEL_ATTR = "_copilot_wanted_model"
_SPAWNED_MODEL_ATTR = "_copilot_spawned_model"


class CopilotProviderError(RuntimeError):
    """The runner marked the session as routed but the provider cannot be read."""


@dataclass(frozen=True)
class CopilotProvider:
    """A managed connection as Copilot sees it. The key is excluded from ``repr``.

    :param base_url: Gateway URL plus route, e.g. ``"https://gateway.example.com/v1"``.
    :param api_key: The project's key.
    :param models: Model entries as configured on the connection, e.g.
        ``({"id": "gpt-4o", "default": True, "wire_api": "chat"},)``.
    """

    base_url: str
    api_key: str = field(repr=False)
    models: tuple[dict[str, Any], ...] = ()
    headers: tuple[tuple[str, str], ...] = ()

    def model(self, requested: str | None) -> str | None:
        """Resolve a listed alias, pass through an unlisted id, or use the default."""
        if requested and requested.strip():
            picked = match_offered_model(self.models, requested)
            return str(picked["id"]) if picked else requested
        default = next((m for m in self.models if m.get("default")), None)
        return str((default or self.models[0])["id"]) if self.models else None

    def _entry(self, model: str | None) -> Mapping[str, Any]:
        return next((m for m in self.models if m.get("id") == model), {})

    def wire_api(self, model: str | None) -> str:
        """Copilot's name for the model's API: ``"responses"`` or ``"completions"``."""
        entry = self._entry(model)
        wire = entry.get("wire_api")
        if not entry and model:
            provider = "azure" if model.lower().startswith(("azure:", "azure/")) else None
            wire = wire_api_for(vendor_family(model), provider=provider)
        return "responses" if wire == "responses" else "completions"

    def max_prompt_tokens(self, model: str | None) -> int | None:
        """The model's context window from the connection, or ``None``."""
        window = self._entry(model).get("context_window")
        return window if isinstance(window, int) and not isinstance(window, bool) else None

    def supports_vision(self, model: str | None) -> bool:
        """Whether the connection explicitly advertises image input for the model."""
        return self._entry(model).get("vision") is True


def provider_from_env(environ: Mapping[str, str]) -> CopilotProvider | None:
    """Read the runner's provider handoff; ``None`` when the session is not routed.

    :param environ: The harness process environment.
    :raises CopilotProviderError: When the handoff is present but incomplete, so
        the session refuses to start rather than run on the user's Copilot sign-in.
    """
    raw = environ.get(PROVIDER_ENV)
    if not raw:
        return None
    key = environ.get(KEY_ENV) or ""
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("base_url"), str) or not key:
        raise CopilotProviderError(
            "The project's managed connection did not reach the Copilot harness; "
            "the session was not started on the GitHub Copilot sign-in instead."
        )
    models = tuple(m for m in data.get("models") or () if isinstance(m, dict) and m.get("id"))
    headers = data.get("headers")
    pairs = (
        tuple((str(k), str(v)) for k, v in headers.items()) if isinstance(headers, dict) else ()
    )
    return CopilotProvider(data["base_url"], key, models, pairs)


def provider_handoff_env(
    base_url: str,
    api_key: str,
    models: tuple[dict[str, Any], ...],
    headers: tuple[tuple[str, str], ...] = (),
) -> dict[str, str]:
    """The environment the runner gives a Copilot harness for a managed connection.

    :param base_url: Gateway URL plus route.
    :param api_key: The project's key.
    :param models: The connection's model entries.
    :param headers: Reporting headers every gateway call carries, e.g. a session id.
    """
    keep = ("id", "default", "wire_api", "context_window", "vision")
    entries = [{k: m[k] for k in keep if k in m} for m in models]
    handoff: dict[str, Any] = {"base_url": base_url, "models": entries}
    if headers:
        handoff["headers"] = dict(headers)
    return {PROVIDER_ENV: json.dumps(handoff), KEY_ENV: api_key}


def sdk_provider_config(provider: CopilotProvider, model: str | None) -> dict[str, Any]:
    """The settings used to build Copilot SDK inference options for *model*.

    :param provider: The session's provider.
    :param model: The session's model.
    """
    config: dict[str, Any] = {
        "type": _PROVIDER_TYPE,
        "base_url": provider.base_url,
        "api_key": provider.api_key,
        "wire_api": provider.wire_api(model),
        "vision": provider.supports_vision(model),
    }
    tokens = provider.max_prompt_tokens(model)
    if tokens is not None:
        config["max_prompt_tokens"] = tokens
    if provider.headers:
        config["headers"] = dict(provider.headers)
    return config


def cli_provider_env(provider: CopilotProvider, model: str | None) -> dict[str, str]:
    """The Copilot CLI ``COPILOT_PROVIDER_*`` environment for *model*.

    :param provider: The session's provider.
    :param model: The model to run; ``None`` lets the CLI pick.
    """
    env = {
        "COPILOT_PROVIDER_TYPE": _PROVIDER_TYPE,
        "COPILOT_PROVIDER_BASE_URL": provider.base_url,
        "COPILOT_PROVIDER_API_KEY": provider.api_key,
        "COPILOT_PROVIDER_WIRE_API": provider.wire_api(model),
    }
    if model:
        env["COPILOT_MODEL"] = model
    if provider.supports_vision(model):
        env["COPILOT_PROVIDER_VISION"] = "true"
    tokens = provider.max_prompt_tokens(model)
    if tokens is not None:
        env["COPILOT_PROVIDER_MAX_PROMPT_TOKENS"] = str(tokens)
    if provider.headers:
        # Newline-separated "Name: Value" pairs (`copilot help environment`).
        env["COPILOT_PROVIDER_HEADERS"] = "\n".join(
            f"{name}: {value}" for name, value in provider.headers
        )
    return env


def take_provider(environ: MutableMapping[str, str]) -> CopilotProvider | None:
    """Read the provider handoff and remove it from *environ*.

    Both variables go: the headers can carry a passthrough key, and the harness hands its
    environment to the CLI and the agent's tools.

    :param environ: The harness process environment (``os.environ``).
    """
    provider = provider_from_env(environ)
    environ.pop(KEY_ENV, None)
    environ.pop(PROVIDER_ENV, None)
    return provider


def wrap_build_copilot_executor(original: Callable[[], Any]) -> Callable[[], Any]:
    """Give the Copilot SDK executor the session's provider, when it has one.

    A managed connection never reaches the Databricks gateway or a selected model provider:
    their settings are cleared before the executor is built, so neither is resolved, required
    or given its key command for the session.
    """

    @functools.wraps(original)
    def build() -> Any:
        provider = take_provider(os.environ)
        if provider is not None:
            os.environ.update(dict.fromkeys(_TRANSPORT_ENVS, ""))
        executor = original()
        if provider is not None:
            executor._managed_provider = provider
        return executor

    return build


def _routed_provider(executor: Any) -> CopilotProvider | None:
    """The session's provider when *executor* drives the Copilot CLI, else ``None``."""
    from omnigent.inner.acp_copilot_policy_hook import is_copilot_command

    command = getattr(getattr(executor, "_config", None), "command", "")
    return provider_from_env(os.environ) if is_copilot_command(command) else None


def acp_spawn_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """Point a Copilot CLI agent at the session's provider, when it has one.

    The CLI starts on the model the turn asked for (see :func:`wrap_acp_run_turn`).
    """
    if request.harness != "acp":
        return None
    executor = request.executor
    before = request.env or {}
    env = dict(before)
    provider = _routed_provider(executor)
    # The handoff itself never reaches the agent; the CLI gets only its own provider variables.
    remove_env_names(env, [KEY_ENV, PROVIDER_ENV])
    if provider is not None:
        remove_env_prefix(env, _CLI_PROVIDER_PREFIX)
        remove_env_names(env, [_CLI_PROVIDERS_CONFIG])
        model = getattr(executor, _WANTED_MODEL_ATTR, None) or provider.model(None)
        setattr(executor, _SPAWNED_MODEL_ATTR, model)
        set_env_values(env, cli_provider_env(provider, model))
    return env_replacement(before, env)


def wrap_acp_run_turn(
    original: Callable[..., AsyncGenerator[Any, None]],
) -> Callable[..., AsyncGenerator[Any, None]]:
    """Run each turn of a routed Copilot CLI agent on the connection model it asked for.

    With ``COPILOT_PROVIDER_*`` the CLI knows only the model in its environment, so a
    turn that asks for another connection model restarts the agent on that model; the
    conversation is replayed into the new ACP session.
    """

    @functools.wraps(original)
    async def _run_turn(
        self: Any,
        messages: list[Any],
        tools: list[Any],
        system_prompt: str,
        config: ExecutorConfig | None = None,
    ) -> AsyncGenerator[Any, None]:
        provider = _routed_provider(self)
        if provider is not None:
            agent = self._config
            pick = (config.model if config else None) or agent.default_model or agent.model
            model = provider.model(pick)
            setattr(self, _WANTED_MODEL_ATTR, model)
            proc = getattr(self, "_proc", None)
            running = proc is not None and proc.returncode is None
            if running and getattr(self, _SPAWNED_MODEL_ATTR, model) != model:
                _logger.info("restarting the Copilot CLI agent on model %r", model)
                await self.close()
                # close() drops the Omnigent tool relay the old cache still names.
                self._mcp = type(self._mcp)(label=agent.name)
                self._active_model = None
            if config is not None:
                config = dataclasses.replace(config, model=model)
        turn = original(self, messages, tools, system_prompt, config)
        try:
            async for event in turn:
                yield event
        finally:
            await turn.aclose()

    return _run_turn
