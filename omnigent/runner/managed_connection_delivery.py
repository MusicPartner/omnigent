"""Deliver a server-managed connection to a harness process at start.

The runner fetches the connection's key from the server's host credential
broker (``GET /hosts/{host_id}/credentials/managed_connections``, the same
launch-token channel the git credential helper uses) and puts it only in the
harness process environment. The key is never written to a file, a launch
argument or a log. Claude Code reads it as ``ANTHROPIC_AUTH_TOKEN``; Codex gets
a generated provider block that names an env var (``env_key``), so the key
stays out of the TOML. Claude's endpoint and model are also pinned in the
session's ``--settings`` file, which no other settings file overrides.

When the key cannot be fetched the session refuses to start rather than run on
another credential.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from omnigent.host.identity_env import HOST_ID_ENV_VAR, HOST_TOKEN_ENV_VAR
from omnigent.project_connections import ProjectConnectionError, split_settings_args

BROKER_PROVIDER = "managed_connections"
#: Env var Codex's generated provider block reads the key from.
CODEX_KEY_ENV = "OMNIGENT_MANAGED_CONNECTION_KEY"
CODEX_PROVIDER_ID = "omnigent_managed"

_TIMEOUT_S = 15.0
_HOST_TOKEN_HEADER = "X-Omnigent-Host-Token"


@dataclass(frozen=True)
class DeliveredConnection:
    """A fetched connection. The key is excluded from ``repr``.

    :param connection_id: The managed connection's id.
    :param base_url: Gateway URL plus route, the URL the harness calls.
    :param api_key: The project's key.
    :param models: Model entries as configured on the connection.
    """

    connection_id: str
    base_url: str
    api_key: str = field(repr=False)
    models: tuple[dict[str, Any], ...] = ()

    @property
    def default_model(self) -> dict[str, Any] | None:
        """The model marked default, else the first, else ``None``."""
        for model in self.models:
            if model.get("default"):
                return model
        return self.models[0] if self.models else None


def _unavailable(reason: str) -> ProjectConnectionError:
    return ProjectConnectionError(
        f"The project's managed connection cannot be used: {reason}. The project enforces it, "
        "so the session was not started on another credential."
    )


async def fetch_managed_connection(
    connection_id: str,
    *,
    session_id: str,
    server_url: str,
    client: httpx.AsyncClient | None = None,
    environ: Mapping[str, str] | None = None,
) -> DeliveredConnection:
    """Fetch a managed connection's key from the credential broker.

    :param connection_id: The connection id from the session's label.
    :param session_id: The session starting; the server vends only if its project binds it.
    :param server_url: The Omnigent server URL.
    :param client: Optional HTTP client (tests inject a transport).
    :param environ: The runner environment holding the host id and launch token.
    :raises ProjectConnectionError: When the host has no launch token, the broker
        declines, or the connection is unusable. The message never contains a key.
    """
    env = os.environ if environ is None else environ
    host_id = (env.get(HOST_ID_ENV_VAR) or "").strip()
    token = (env.get(HOST_TOKEN_ENV_VAR) or "").strip()
    if not host_id or not token:
        raise _unavailable(
            "this host has no launch token for the credential broker (managed connections "
            "are delivered to managed hosts)"
        )
    url = f"{server_url.rstrip('/')}/v1/hosts/{host_id}/credentials/{BROKER_PROVIDER}"
    owned = client is None
    http = client or httpx.AsyncClient(timeout=_TIMEOUT_S)
    try:
        response = await http.get(
            url,
            params={"connection": connection_id, "session": session_id},
            headers={_HOST_TOKEN_HEADER: token},
        )
    except httpx.HTTPError as exc:
        raise _unavailable(
            f"the credential broker is unreachable ({type(exc).__name__})"
        ) from None
    finally:
        if owned:
            await http.aclose()
    if response.status_code != 200:
        raise _unavailable(f"the credential broker answered {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise _unavailable("the credential broker returned an unreadable answer") from None
    if (
        not isinstance(data, dict)
        or not data.get("connected")
        or not isinstance(data.get("api_key"), str)
        or not data["api_key"]
        or not isinstance(data.get("base_url"), str)
    ):
        raise _unavailable("it is deleted, not visible to the session owner, or not bound")
    models = tuple(m for m in data.get("models") or () if isinstance(m, dict))
    return DeliveredConnection(connection_id, data["base_url"], data["api_key"], models)


def _model_id(connection: DeliveredConnection) -> str | None:
    model = connection.default_model
    return str(model["id"]) if model else None


def claude_env(connection: DeliveredConnection) -> dict[str, str]:
    """Environment that points Claude Code at the gateway with the project's key.

    ``ANTHROPIC_API_KEY`` is set empty so no other key wins; every model tier maps
    to the connection's default model, the one the gateway is known to serve.

    :param connection: The fetched connection.
    """
    env = {
        "ANTHROPIC_BASE_URL": connection.base_url,
        "ANTHROPIC_AUTH_TOKEN": connection.api_key,
        "ANTHROPIC_API_KEY": "",
    }
    model = _model_id(connection)
    if model:
        env["ANTHROPIC_MODEL"] = model
        for tier in ("OPUS", "SONNET", "HAIKU"):
            env[f"ANTHROPIC_DEFAULT_{tier}_MODEL"] = model
        env["ANTHROPIC_SMALL_FAST_MODEL"] = model
    return env


# Claude Code reads "0" as off for a provider switch; empty headers add none.
_CLAUDE_ENDPOINT_PINS = {
    "ANTHROPIC_CUSTOM_HEADERS": "",
    "CLAUDE_CODE_USE_BEDROCK": "0",
    "CLAUDE_CODE_USE_VERTEX": "0",
    "CLAUDE_CODE_USE_FOUNDRY": "0",
}


def claude_settings_env(connection: DeliveredConnection) -> dict[str, str]:
    """The non-secret part of :func:`claude_env`, plus the provider switches turned off.

    Pinned in the ``env`` of the session's ``--settings`` file, so a user or
    repository settings file cannot point the session's key at another endpoint
    or provider. The key itself stays in the process environment.

    :param connection: The fetched connection.
    """
    env = claude_env(connection)
    del env["ANTHROPIC_AUTH_TOKEN"]
    return {**env, **_CLAUDE_ENDPOINT_PINS}


def pin_claude_settings_env(claude_args: Sequence[str], env: Mapping[str, str]) -> None:
    """Add *env* to the ``env`` of the settings file the launch passes with ``--settings``.

    Settings given on the command line take precedence over the user's and the
    repository's settings files. Does nothing when *env* is empty.

    :param claude_args: The augmented Claude launch args, which end with Omnigent's ``--settings``.
    :param env: The variables to pin, e.g. from :func:`claude_settings_env`.
    :raises ProjectConnectionError: When the args name no settings file to pin them in.
    """
    if not env:
        return
    _, values = split_settings_args(claude_args)
    if not values:
        raise ProjectConnectionError(
            "The managed connection's endpoint cannot be pinned: the launch has no settings file."
        )
    path = Path(values[-1])
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings["env"] = {**(settings.get("env") or {}), **env}
    # Rewrite in place so the file keeps its owner-only permissions.
    path.write_text(json.dumps(settings, separators=(",", ":")), encoding="utf-8")


def codex_env(connection: DeliveredConnection) -> dict[str, str]:
    """Environment variable the generated Codex provider block reads the key from."""
    return {CODEX_KEY_ENV: connection.api_key}


def codex_config_overrides(connection: DeliveredConnection) -> list[str]:
    """Codex ``-c`` overrides selecting a generated provider that reads its key from the env.

    :param connection: The fetched connection.
    """
    model = connection.default_model
    wire_api = "responses"  # codex no longer accepts any other wire protocol
    overrides = [f'model_provider="{CODEX_PROVIDER_ID}"']
    if model:
        overrides.append(f"model={json.dumps(str(model['id']))}")
        window = model.get("context_window")
        if isinstance(window, int) and not isinstance(window, bool) and window > 0:
            overrides.append(f"model_context_window={window}")
    overrides.append(
        f"model_providers.{CODEX_PROVIDER_ID}="
        '{name="Omnigent managed connection",'
        f"base_url={json.dumps(connection.base_url)},"
        f"env_key={json.dumps(CODEX_KEY_ENV)},"
        f'wire_api="{wire_api}"}}'
    )
    return overrides
