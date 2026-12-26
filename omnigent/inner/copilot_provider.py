"""The handoff of a managed route to a Copilot harness process (fork, transitional).

The runner hands a Copilot harness process its route in two environment variables:
:data:`PROVIDER_ENV` (gateway URL, models and headers, JSON) and :data:`KEY_ENV` (the key).
Upstream's ``HARNESS_COPILOT_PROVIDER_*`` transport carries neither the headers, the
per-model facts nor a literal key, so a managed route needs this codec.
:mod:`omnigent._fork.copilot_routes` turns the decoded route into the Copilot SDK provider
and the Copilot CLI environment.

The key leaves the harness process environment as soon as it is read, so the Copilot CLI the
SDK starts, and the commands its agent runs, do not inherit it.
"""

from __future__ import annotations

import functools
import json
import os
import re
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from typing import TYPE_CHECKING, Any

from omnigent.model_routes import PreparedRoute, RoutedModelInfo

if TYPE_CHECKING:
    from omnigent.onboarding.provider_config import FamilyConfig

PROVIDER_ENV = "OMNIGENT_COPILOT_PROVIDER"
KEY_ENV = "OMNIGENT_MANAGED_CONNECTION_KEY"

# Gateways behind managed connections speak the OpenAI API.
OPENAI_FAMILY = "openai"
_ROUTE_SOURCE = "managed-connection"
# Copilot CLI flags that can open a session on another host, which the connection's
# environment does not reach, or pick another login. Its server lets every program on this
# machine open sessions, and those do not use the connection.
COPILOT_REFUSED_FLAGS = (
    "--connect",
    "--cloud",
    "--environment",
    "--ahp",
    "--host-ahp",
    "--host-environment",
    "--remote",
    "--resume",
    "--continue",
    "-r",
    "--session-id",
    "--auth-token-env",
    "--config-dir",
    "--server",
    "--headless",
    "--ui-server",
)
# The harness reads these to build its Databricks gateway or model provider transport.
_TRANSPORT_ENVS = (
    "HARNESS_COPILOT_GATEWAY",
    "HARNESS_COPILOT_PROVIDER_BASE_URL",
    "HARNESS_COPILOT_PROVIDER_TYPE",
    "HARNESS_COPILOT_PROVIDER_AUTH_COMMAND",
    "HARNESS_COPILOT_PROVIDER_WIRE_API",
)


class CopilotProviderError(RuntimeError):
    """The runner marked the session as routed but the provider cannot be read."""


def found_flag(args: Sequence[str], flags: Sequence[str]) -> str | None:
    """The first of *flags* that *args* use, also as ``--flag=value`` or ``-fvalue``."""
    for arg in args:
        if arg == "--":
            break
        # Copilot's ``-s`` takes no value, so its CLI reads ``-sr`` as ``-s -r``.
        arg = re.sub(r"^-s+r", "-r", arg)
        for flag in flags:
            if arg == flag or arg.startswith(f"{flag}=" if flag.startswith("--") else flag):
                return flag
    return None


def copilot_route(
    base_url: str,
    api_key: str,
    models: tuple[dict[str, Any], ...],
    headers: tuple[tuple[str, str], ...] = (),
) -> PreparedRoute:
    """A connection as a route: a gateway provider with one ``openai`` family.

    :param base_url: Gateway URL plus route, e.g. ``"https://gateway.example.com/v1"``.
    :param api_key: The project's key.
    :param models: Model entries as configured on the connection, e.g.
        ``({"id": "gpt-4o", "default": True, "wire_api": "chat"},)``.
    :param headers: Reporting headers every gateway call carries, e.g. a session id.
    """
    from omnigent.onboarding.provider_config import FamilyConfig, ProviderEntry

    infos: dict[str, RoutedModelInfo] = {}
    for entry in models:
        model_id = entry.get("id")
        if not model_id or model_id in infos:
            continue
        wire, window = entry.get("wire_api"), entry.get("context_window")
        infos[model_id] = RoutedModelInfo(
            vision=entry.get("vision") is True,
            wire_api=wire if isinstance(wire, str) else None,
            max_prompt_tokens=window
            if isinstance(window, int) and not isinstance(window, bool)
            else None,
            default=bool(entry.get("default")),
        )
    default = next((name for name, info in infos.items() if info.default), next(iter(infos), None))
    family = FamilyConfig(
        base_url, api_key=api_key, models={} if default is None else {"default": default}
    )
    provider = ProviderEntry(_ROUTE_SOURCE, "gateway", {OPENAI_FAMILY: family})
    return PreparedRoute(_ROUTE_SOURCE, "copilot", provider, infos, headers)


def provider_from_env(environ: Mapping[str, str]) -> PreparedRoute | None:
    """Read the runner's route handoff; ``None`` when the session is not routed.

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
    return copilot_route(data["base_url"], key, models, pairs)


def route_family(route: PreparedRoute) -> FamilyConfig:
    """The ``openai`` family of a route built by :func:`copilot_route`."""
    assert route.provider is not None
    return route.provider.families[OPENAI_FAMILY]


def provider_handoff_env(route: PreparedRoute) -> dict[str, str]:
    """The environment the runner gives a Copilot harness for a managed route."""
    family = route_family(route)
    entries = []
    for model_id, info in route.models.items():
        entry: dict[str, Any] = {"id": model_id}
        if info.default:
            entry["default"] = True
        if info.wire_api is not None:
            entry["wire_api"] = info.wire_api
        if info.max_prompt_tokens is not None:
            entry["context_window"] = info.max_prompt_tokens
        if info.vision:
            entry["vision"] = True
        entries.append(entry)
    handoff: dict[str, Any] = {"base_url": family.base_url, "models": entries}
    if route.headers:
        handoff["headers"] = dict(route.headers)
    return {PROVIDER_ENV: json.dumps(handoff), KEY_ENV: family.api_key or ""}


def take_provider(environ: MutableMapping[str, str]) -> PreparedRoute | None:
    """Read the route handoff and remove it from *environ*.

    Both variables go: the headers can carry a passthrough key, and the harness hands its
    environment to the CLI and the agent's tools.

    :param environ: The harness process environment (``os.environ``).
    """
    route = provider_from_env(environ)
    environ.pop(KEY_ENV, None)
    environ.pop(PROVIDER_ENV, None)
    return route


def wrap_build_copilot_executor(original: Callable[[], Any]) -> Callable[[], Any]:
    """Give the Copilot SDK executor the session's route, when it has one.

    A managed connection never reaches the Databricks gateway or a selected model provider:
    their settings are cleared before the executor is built, so neither is resolved, required
    or given its key command for the session.
    """
    taken: PreparedRoute | None = None

    @functools.wraps(original)
    def build() -> Any:
        nonlocal taken
        # A failed turn builds a new executor in the same worker, after the handoff was removed.
        route = taken = take_provider(os.environ) or taken
        if route is not None:
            os.environ.update(dict.fromkeys(_TRANSPORT_ENVS, ""))
        executor = original()
        if route is not None:
            executor._managed_provider = route
        return executor

    return build
