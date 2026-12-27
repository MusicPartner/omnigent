"""Deliver a server-managed connection to a harness process at start.

The runner fetches the connection's key from the server and puts it only in the
harness process environment. A managed sandbox host asks the host credential
broker (``GET /hosts/{host_id}/credentials/managed_connections``, the same
launch-token channel the git credential helper uses). A runner on a person's own
host has no launch token and asks
``GET /managed-connections/{id}/session-credential`` with its sign-in and its
tunnel binding token instead. The key is never written to a file, a launch
argument or a log. Claude Code reads it as ``ANTHROPIC_AUTH_TOKEN``, in a terminal
through a key helper (:func:`claude_key_helper`); Codex gets
a generated provider block that names an env var (``env_key``), so the key
stays out of the TOML. Claude's endpoint and model are also pinned in the
session's ``--settings`` file, which no other settings file overrides.

A harness on a passthrough key (``subscription_passthrough``) gets no inference
credential: the delivered key is the connection's Archestra passthrough key, sent
only as ``X-Archestra-Virtual-Key`` while Claude Code or Codex keeps its own login
and Copilot sends this host's GitHub sign-in (:func:`copilot_passthrough_provider`).

When the key cannot be fetched, or the connection stores no key of the kind the
session's harness sends, the session refuses to start rather than run on another
credential.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from omnigent.gateway_models import (
    ARCHESTRA_CLAUDE_CODE_AGENT,
    ARCHESTRA_CODEX_AGENT,
    ARCHESTRA_COPILOT_AGENT,
    AUTH_MODES,
    AUTH_SUBSCRIPTION,
    AUTH_VIRTUAL_KEY,
    CONNECTION_KEY_MISSING,
    FAMILY_LABELS,
    PASSTHROUGH_KEY_HEADER,
    PASSTHROUGH_KEY_MISSING,
    backing_name,
    claude_name,
    default_model_for,
    match_offered_model,
    models_for_family,
    offered_claude_name,
    vendor_family,
    wire_api_for,
)
from omnigent.host.identity_env import HOST_ID_ENV_VAR, HOST_TOKEN_ENV_VAR
from omnigent.inner.sdk_connection_handoff import CLAUDE_SUBAGENT_MODEL_ENV
from omnigent.inner.secret_env import remove_env_names
from omnigent.models.claude_model_vocabulary import ALIAS_MODEL_ENV_VARS
from omnigent.project_connections import (
    CLAUDE_PROVIDER_SWITCHES,
    ProjectConnectionError,
    ambient_credentials_to_strip,
    split_selector_args,
)
from omnigent.runner.identity import (
    RUNNER_TUNNEL_BINDING_TOKEN_ENV_VAR,
    RUNNER_TUNNEL_TOKEN_HEADER,
)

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
    :param models: Model entries as configured on the connection; each may carry
        ``anthropic_id``, the name Claude Code sends.
    :param anthropic_base_url: The base URL Claude Code calls; empty from an older
        server, which serves ``base_url`` for every harness.
    :param auth_mode: ``virtual_key`` (``api_key`` is the inference key) or
        ``subscription_passthrough`` (``api_key`` only names the person).
    :param headers: Reporting headers the server asks every gateway call to carry.
    :param openai_base_url: The base URL Codex calls on its own login (Archestra's
        OpenAI proxy); empty when the connection has none.
    :param copilot_base_url: The base URL Copilot calls on its own GitHub sign-in
        (Archestra's GitHub Copilot proxy); empty when the connection has none.
    :param enforced: Whether the project allows no other model access; an older server
        does not say, which counts as enforced.
    """

    connection_id: str
    base_url: str
    api_key: str = field(repr=False)
    models: tuple[dict[str, Any], ...] = ()
    anthropic_base_url: str = ""
    auth_mode: str = AUTH_VIRTUAL_KEY
    headers: tuple[tuple[str, str], ...] = ()
    openai_base_url: str = ""
    copilot_base_url: str = ""
    enforced: bool = True

    @property
    def subscription(self) -> bool:
        """Whether the harness keeps its own login and ``api_key`` only names the person."""
        return self.auth_mode == AUTH_SUBSCRIPTION

    def default_model(self, family: str) -> dict[str, Any] | None:
        """The model *family* runs by default, else ``None`` (the harness's own default).

        :param family: ``"claude"``, ``"codex"`` or ``"copilot"``.
        """
        return default_model_for(self.models, family)


def _unavailable(
    reason: str,
    remedy: str = "If starting the session again does not help, ask the server's administrator.",
) -> ProjectConnectionError:
    """The refusal of a session whose connection cannot be used, enforced or not.

    :param reason: What is wrong, without a full stop.
    :param remedy: What the person can do about it, as a sentence.
    """
    return ProjectConnectionError(f"The project's connection can't be used: {reason}. {remedy}")


_CHECK_GATEWAY = (
    "Check its gateway under Settings > Model connections, then start the session again."
)


#: The key a session's connection does not store, by reply ``problem``.
_MISSING_KEY = {
    PASSTHROUGH_KEY_MISSING: "passthrough key",
    CONNECTION_KEY_MISSING: "inference API key",
}


class ConnectionKeyMissingError(ProjectConnectionError):
    """The connection stores no key of the kind the session's harness sends."""

    def __init__(self, message: str, *, enforced: bool) -> None:
        """
        :param enforced: Whether the project allows no other model access.
        """
        super().__init__(message)
        self.enforced = enforced


def _key_missing(problem: str, family: object, *, enforced: bool) -> ConnectionKeyMissingError:
    """The refusal for a session whose connection stores no key of the kind its harness sends.

    :param problem: ``"passthrough_key_missing"`` or ``"connection_key_missing"``.
    :param family: The session's harness family from the reply, e.g. ``"codex"``.
    :param enforced: Whether the project allows no other model access.
    """
    harness = FAMILY_LABELS.get(family if isinstance(family, str) else "", "this agent")
    # The cause comes first: the session's error label keeps only the start of a long message.
    return ConnectionKeyMissingError(
        f"This project's connection has no {_MISSING_KEY[problem]}, which {harness} needs. Add it "
        "under Settings > Model connections, then start the session again.",
        enforced=enforced,
    )


#: What a Copilot session on a passthrough key is told when this host has no GitHub sign-in it
#: can read. ``copilot login`` is no way out: it stores its token in the credential store.
COPILOT_SIGN_IN_NEEDED = (
    "This project's connection uses your own GitHub sign-in, but the host has none it can read. "
    'Under Settings > Model connections, take Copilot out of "Use a passthrough key for" and add '
    "an inference API key, then start the session again."
)


async def _runner_auth_headers(server_url: str) -> dict[str, str]:
    """The headers this runner signs its own server calls with (sign-in only)."""
    from omnigent.cli_auth import databricks_request_headers
    from omnigent.runner._entry import _make_auth_token_factory

    factory = await asyncio.to_thread(_make_auth_token_factory)
    bearer = await asyncio.to_thread(factory) if factory is not None else None
    return databricks_request_headers(server_url, bearer_token=bearer)


def _broker_request(
    connection_id: str, *, session_id: str, server_url: str, env: Mapping[str, str]
) -> tuple[str, dict[str, str], dict[str, str]] | None:
    """The launch-token broker request of a managed sandbox host, or ``None`` elsewhere."""
    host_id = (env.get(HOST_ID_ENV_VAR) or "").strip()
    token = (env.get(HOST_TOKEN_ENV_VAR) or "").strip()
    if not host_id or not token:
        return None
    url = f"{server_url.rstrip('/')}/v1/hosts/{host_id}/credentials/{BROKER_PROVIDER}"
    params = {"connection": connection_id, "session": session_id}
    return url, params, {_HOST_TOKEN_HEADER: token}


async def fetch_managed_connection(
    connection_id: str,
    *,
    session_id: str,
    server_url: str,
    client: httpx.AsyncClient | None = None,
    environ: Mapping[str, str] | None = None,
    auth_headers: Callable[[str], Awaitable[dict[str, str]]] = _runner_auth_headers,
) -> DeliveredConnection:
    """Fetch a managed connection's key from the server.

    A managed sandbox host asks the launch-token broker. A runner on a person's
    own host has no launch token; it asks for its own session's key with its
    sign-in and its tunnel binding token, which only the session's runner holds.

    :param connection_id: The connection id from the session's label.
    :param session_id: The session starting; the server vends only if its project binds it.
    :param server_url: The Omnigent server URL.
    :param client: Optional HTTP client (tests inject a transport).
    :param environ: The runner environment holding the launch or binding token.
    :param auth_headers: Builds the runner's sign-in headers for *server_url*.
    :raises ProjectConnectionError: When the runner has neither token, the server
        declines, or the connection is unusable. The message never contains a key.
    """
    env = os.environ if environ is None else environ
    request = _broker_request(connection_id, session_id=session_id, server_url=server_url, env=env)
    if request is None:
        binding = (env.get(RUNNER_TUNNEL_BINDING_TOKEN_ENV_VAR) or "").strip()
        if not binding:
            raise _unavailable(
                "the host has no valid token for the server",
                "Restart Omnigent on the host, then start the session again.",
            )
        url = (
            f"{server_url.rstrip('/')}/v1/managed-connections/"
            f"{quote(connection_id, safe='')}/session-credential"
        )
        headers = {**await auth_headers(server_url), RUNNER_TUNNEL_TOKEN_HEADER: binding}
        request = (url, {"session": session_id}, headers)
    url, params, headers = request
    owned = client is None
    http = client or httpx.AsyncClient(timeout=_TIMEOUT_S)
    try:
        response = await http.get(url, params=params, headers=headers)
    except httpx.HTTPError as exc:
        raise _unavailable(
            f"the host can't reach the server ({type(exc).__name__})",
            "Check the host's network connection, then start the session again.",
        ) from None
    finally:
        if owned:
            await http.aclose()
    if response.status_code != 200:
        raise _unavailable(f"the server answered {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise _unavailable("the server returned an unreadable answer") from None
    if isinstance(data, dict) and data.get("problem") in _MISSING_KEY:
        raise _key_missing(
            data["problem"], data.get("family"), enforced=data.get("enforced") is not False
        )
    if (
        not isinstance(data, dict)
        or not data.get("connected")
        or not isinstance(data.get("api_key"), str)
        or not data["api_key"]
        or not isinstance(data.get("base_url"), str)
    ):
        raise _unavailable(
            "it was deleted, or the project or you can no longer use it",
            "Choose a connection under Model connections in the project's settings, then start "
            "the session again.",
        )
    models = tuple(m for m in data.get("models") or () if isinstance(m, dict))
    anthropic_url = data.get("anthropic_base_url")
    auth_mode = data.get("auth_mode")
    openai_url = data.get("openai_base_url")
    copilot_url = data.get("copilot_base_url")
    return DeliveredConnection(
        connection_id,
        data["base_url"],
        data["api_key"],
        models,
        anthropic_url if isinstance(anthropic_url, str) else "",
        auth_mode if auth_mode in AUTH_MODES else AUTH_VIRTUAL_KEY,
        _header_pairs(data.get("headers")),
        openai_url if isinstance(openai_url, str) else "",
        copilot_url if isinstance(copilot_url, str) else "",
        enforced=data.get("enforced") is not False,
    )


_HEADER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
_HEADER_VALUE = re.compile(r"^[A-Za-z0-9._:/@+=-]{1,256}$")


def _header_pairs(raw: object) -> tuple[tuple[str, str], ...]:
    """The server's reporting headers that are safe to place in an env block or TOML.

    A name or value with a space, newline or quote is dropped, so a header can never
    add a line to ``ANTHROPIC_CUSTOM_HEADERS`` or break out of a provider table.
    """
    if not isinstance(raw, dict):
        return ()
    return tuple(
        (name, value)
        for name, value in raw.items()
        if isinstance(name, str)
        and isinstance(value, str)
        and _HEADER_NAME.match(name)
        and _HEADER_VALUE.match(value)
    )


def _model_id(connection: DeliveredConnection) -> str | None:
    model = connection.default_model("claude")
    return claude_name(model) if model else None


def claude_model_for(connection: DeliveredConnection, requested: str | None) -> str | None:
    """Resolve a listed Claude alias, pass through an unlisted id, or use the default."""
    if not requested or not requested.strip():
        return _model_id(connection)
    offered = models_for_family(connection.models, "claude")
    return offered_claude_name(offered, requested) or requested


def claude_custom_headers(connection: DeliveredConnection) -> str:
    """Claude Code's ``ANTHROPIC_CUSTOM_HEADERS`` block: newline-separated ``Name: value``.

    A subscription connection sends what Archestra's own Claude Code setup sends: the Claude
    Code client id and the person's passthrough key. Then the server's reporting headers.
    The Databricks attribution helper does not apply: these gateways take no such headers.
    """
    pairs = (
        [ARCHESTRA_CLAUDE_CODE_AGENT, (PASSTHROUGH_KEY_HEADER, connection.api_key)]
        if connection.subscription
        else []
    )
    return "\n".join(f"{name}: {value}" for name, value in [*pairs, *connection.headers])


def claude_env(connection: DeliveredConnection) -> dict[str, str]:
    """Environment that points Claude Code at the gateway with the project's key.

    ``ANTHROPIC_API_KEY`` is set empty so no other key wins; each short model
    name maps to the model the connection offers for it, as at launch, and a tier it does
    not offer to its default Claude model.

    A subscription connection delivers no token: Claude Code keeps its own claude.ai
    login (any token variable would switch it to per-token billing) and the person's
    passthrough key travels in ``ANTHROPIC_CUSTOM_HEADERS``.

    :param connection: The fetched connection.
    """
    env = {"ANTHROPIC_BASE_URL": connection.anthropic_base_url or connection.base_url}
    if not connection.subscription:
        env["ANTHROPIC_AUTH_TOKEN"] = connection.api_key
        env["ANTHROPIC_API_KEY"] = ""
    headers = claude_custom_headers(connection)
    if headers:
        env["ANTHROPIC_CUSTOM_HEADERS"] = headers
    model = _model_id(connection)
    if model:
        env["ANTHROPIC_MODEL"] = model
        offered = models_for_family(connection.models, "claude")
        for alias, variable in ALIAS_MODEL_ENV_VARS.items():
            served = offered_claude_name(offered, alias)
            if served or alias != "fable":
                env[variable] = served or model
        env["ANTHROPIC_SMALL_FAST_MODEL"] = env[ALIAS_MODEL_ENV_VARS["haiku"]]
    return env


#: Proxy and CA variables that can send a session's key through another host.
NETWORK_REDIRECT_ENV = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "NODE_EXTRA_CA_CERTS",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
)


#: What decides how Claude Code's own requests travel, whom they trust and which client
#: certificate they show.
CLAUDE_REQUEST_ENV = (
    *NETWORK_REDIRECT_ENV,
    "NODE_TLS_REJECT_UNAUTHORIZED",
    "SSL_CERT_DIR",
    "CLAUDE_CODE_CERT_STORE",
    "CLAUDE_CODE_CLIENT_CERT",
    "CLAUDE_CODE_CLIENT_KEY",
    "CLAUDE_CODE_CLIENT_KEY_PASSPHRASE",
    "CLAUDE_CODE_PROXY_RESOLVES_HOSTS",
)

#: The network variables a host-managed Claude Code takes from no settings file. The added ones
#: are for the programs it starts.
_CLAUDE_NETWORK_ENV = (
    *CLAUDE_REQUEST_ENV,
    "CURL_CA_BUNDLE",
    "GIT_SSL_CAINFO",
    "PIP_CERT",
    "CARGO_HTTP_CAINFO",
)

#: ``SSL_CERT_DIR`` when nobody set it. Empty would leave OpenSSL programs on Linux without any
#: certificate; on Windows this path would be a folder that any user can create.
_DEFAULT_CERT_DIR = "" if sys.platform == "win32" else "/etc/ssl/certs"


def person_claude_env(connection: DeliveredConnection) -> dict[str, str]:
    """The network variables and sub-agent model of the person's own Claude settings.

    Never the project's: a repository must not name a proxy or a certificate. A name is given
    in every spelling the session knows, so that none of them keeps the host's value. The
    model is left out when the connection does not offer it, and turned off certificate checks
    when the connection's own key travels over the requests.

    :param connection: The fetched connection.
    """
    from omnigent.onboarding.ambient import read_claude_user_settings_with_sources

    env = (read_claude_user_settings_with_sources()[0] or {}).get("env")
    given = {
        str(name).upper(): value
        for name, value in (env.items() if isinstance(env, dict) else ())
        if isinstance(value, str)
    }
    if not connection.subscription:
        given.pop("NODE_TLS_REJECT_UNAUTHORIZED", None)
    carried = {name: given[name.upper()] for name in _CLAUDE_NETWORK_ENV if name.upper() in given}
    model = offered_claude_name(
        models_for_family(connection.models, "claude"), given.get(CLAUDE_SUBAGENT_MODEL_ENV)
    )
    return {**carried, CLAUDE_SUBAGENT_MODEL_ENV: model} if model else carried


def host_network_env(names: Sequence[str] = NETWORK_REDIRECT_ENV) -> dict[str, str]:
    """The proxy and CA variables as the host process set them; empty means unset.

    An operator's proxy on the host keeps working; a repository settings file or
    agent spec cannot add one.

    :param names: The variables to read.
    """
    return {name: os.environ.get(name, "") for name in names}


def claude_settings_env(connection: DeliveredConnection) -> dict[str, str]:
    """The non-secret part of :func:`claude_env`, plus the provider switches turned off.

    Pinned in the ``env`` of the session's ``--settings`` file, so a user or
    repository settings file cannot point the session's key at another endpoint
    or provider. The inference key itself stays in the process environment. The
    custom headers are pinned too (empty when none), so a settings file cannot add
    or replace one. Both token variables are pinned empty: a token in a settings file
    would replace the connection's key, or the person's own login. A subscription
    connection's passthrough key, which only names
    the person, is in them and so in the session's private settings file. The proxy and
    certificates (:data:`CLAUDE_REQUEST_ENV`) of the person's own settings are pinned over the
    host's, as Claude Code itself orders them; what neither names is pinned as unset.

    :param connection: The fetched connection.
    """
    env = {**claude_env(connection), "ANTHROPIC_AUTH_TOKEN": "", "ANTHROPIC_API_KEY": ""}
    network = host_network_env(CLAUDE_REQUEST_ENV)
    network |= {k: v for k, v in person_claude_env(connection).items() if k in network}
    network["SSL_CERT_DIR"] = network["SSL_CERT_DIR"] or _DEFAULT_CERT_DIR
    return {
        **env,
        # Claude Code reads "0" as off; empty headers add none.
        **dict.fromkeys(CLAUDE_PROVIDER_SWITCHES, "0"),
        **network,
        "ANTHROPIC_CUSTOM_HEADERS": claude_custom_headers(connection),
    }


def claude_key_env_name(session_id: str) -> str:
    """The variable that holds the connection's key for a terminal's key helper.

    A settings file can set any variable whose name it knows, so the name holds the session's
    id. It stays the same when the session starts again: a background session of Claude reads
    the environment that its supervisor process got at an earlier start.
    """
    return f"OMNIGENT_CLAUDE_KEY_{re.sub(r'[^0-9A-Za-z]', '_', session_id).upper()}"


def claude_key_helper(key_env: str) -> str:
    """The ``apiKeyHelper`` command that prints the variable *key_env*, not the key itself."""
    code = f"import os;print(os.environ['{key_env}'])"
    # Forward slashes: both cmd and a POSIX shell take them inside double quotes.
    return f'"{Path(sys.executable).as_posix()}" -I -S -c "{code}"'


def pin_claude_settings_env(
    claude_args: Sequence[str], env: Mapping[str, str], *, key_env: str = ""
) -> None:
    """Pin a managed connection's *env* in the settings file the launch passes with ``--settings``.

    Settings given on the command line take precedence over the user's and the
    repository's settings files. That includes the key helper, which outranks a login: the
    connection's own, or an empty one, replaces the host provider's and any in those files.
    The credentials of a merged ``--settings`` argument go. Does nothing when *env* is empty.

    :param claude_args: The augmented Claude launch args, which end with Omnigent's ``--settings``.
    :param env: The variables to pin, e.g. from :func:`claude_settings_env`.
    :param key_env: The variable that holds the connection's key; empty on an own login.
    :raises ProjectConnectionError: When the args name no settings file to pin them in.
    """
    if not env:
        return
    _, values = split_selector_args(claude_args, "claude")
    if not values:
        raise ProjectConnectionError(
            "The project's connection can't be used: Claude was started without a settings file."
        )
    path = Path(values[-1])
    settings = json.loads(path.read_text(encoding="utf-8"))
    given = dict(settings.get("env") or {})
    remove_env_names(given, ambient_credentials_to_strip("claude"))
    settings["env"] = {**given, **env}
    settings["apiKeyHelper"] = claude_key_helper(key_env) if key_env else ""
    # Rewrite in place so the file keeps its owner-only permissions.
    path.write_text(json.dumps(settings, separators=(",", ":")), encoding="utf-8")


def codex_env(connection: DeliveredConnection) -> dict[str, str]:
    """Environment variable the generated Codex provider block reads the key from.

    The inference key (``env_key``), or on own login the person's passthrough key,
    which the provider sends as a header (``env_http_headers``).
    """
    return {CODEX_KEY_ENV: connection.api_key}


def _http_headers_toml(headers: Sequence[tuple[str, str]]) -> str:
    """The ``http_headers={...},`` entry of Codex's provider table; empty without headers."""
    if not headers:
        return ""
    body = ",".join(f"{json.dumps(name)}={json.dumps(value)}" for name, value in headers)
    return f"http_headers={{{body}}},"


def codex_model_entry(
    connection: DeliveredConnection, model_pick: str | None
) -> dict[str, Any] | None:
    """Resolve a listed Codex alias, pass through an unlisted id, or use the default."""
    if not model_pick or not model_pick.strip():
        return connection.default_model("codex")
    return match_offered_model(models_for_family(connection.models, "codex"), model_pick) or {
        "id": model_pick
    }


def codex_model_name(connection: DeliveredConnection, model: Mapping[str, Any]) -> str:
    """The model name Codex sends: on own login the bare name Archestra's OpenAI proxy takes.

    :param connection: The fetched connection.
    :param model: A model entry, e.g. ``{"id": "openai:gpt-6-luna"}``.
    """
    model_id = str(model["id"])
    return backing_name(model_id) if connection.subscription else model_id


def codex_config_overrides(
    connection: DeliveredConnection, *, model_pick: str | None = None
) -> list[str]:
    """Codex ``-c`` overrides selecting a generated provider that reads its key from the env.

    A virtual-key connection's provider sends the key as its bearer (``env_key``). On
    own login the provider is Archestra's OpenAI proxy with ``requires_openai_auth``,
    so Codex sends its stored login, and the passthrough key travels as a header.

    :param connection: The fetched connection.
    :param model_pick: The session's chosen model, or ``None`` for the connection default.
    """
    model = codex_model_entry(connection, model_pick)
    wire_api = "responses"  # codex no longer accepts any other wire protocol
    overrides = [f'model_provider="{CODEX_PROVIDER_ID}"']
    if model:
        overrides.append(f"model={json.dumps(codex_model_name(connection, model))}")
        window = model.get("context_window")
        if isinstance(window, int) and not isinstance(window, bool) and window > 0:
            overrides.append(f"model_context_window={window}")
    if connection.subscription:
        # Own login: Codex authenticates with its stored ChatGPT or API-key login
        # (requires_openai_auth) and names the person with a header read from the env.
        if not connection.openai_base_url:
            # Never send the person's own login to the model router instead.
            raise _unavailable("the server named no OpenAI proxy for it", _CHECK_GATEWAY)
        access = (
            f"base_url={json.dumps(connection.openai_base_url)},"
            "requires_openai_auth=true,"
            f"env_http_headers={{{json.dumps(PASSTHROUGH_KEY_HEADER)}={json.dumps(CODEX_KEY_ENV)}}},"
            + _http_headers_toml([ARCHESTRA_CODEX_AGENT, *connection.headers])
        )
    else:
        access = (
            f"base_url={json.dumps(connection.base_url)},"
            f"env_key={json.dumps(CODEX_KEY_ENV)}," + _http_headers_toml(connection.headers)
        )
    overrides.append(
        f"model_providers.{CODEX_PROVIDER_ID}="
        '{name="Omnigent managed connection",' + access + f'wire_api="{wire_api}"}}'
    )
    return overrides


def copilot_passthrough_provider(
    connection: DeliveredConnection, github_token: str | None
) -> tuple[str, str, tuple[dict[str, Any], ...], tuple[tuple[str, str], ...]]:
    """Copilot's BYOK provider for a connection on a passthrough key.

    What Archestra's Copilot CLI setup configures: the provider is Archestra's GitHub
    Copilot proxy, its key the person's own GitHub OAuth token, and the passthrough key
    travels as a header next to Archestra's Copilot client id. A model that names no
    API gets its vendor's (OpenAI models answer only the Responses API there).

    :param connection: The fetched connection; its ``api_key`` is the passthrough key.
    :param github_token: This host's GitHub token for Copilot, or ``None``.
    :returns: ``(base_url, provider key, models, headers)``.
    :raises ProjectConnectionError: When the host has no GitHub Copilot sign-in, or the
        server named no Copilot proxy.
    """
    if not github_token:
        raise ProjectConnectionError(COPILOT_SIGN_IN_NEEDED)
    if not connection.copilot_base_url:
        raise _unavailable("the server named no GitHub Copilot proxy for it", _CHECK_GATEWAY)
    models = tuple(
        {**m, "wire_api": m.get("wire_api") or wire_api_for(vendor_family(str(m["id"])))}
        for m in models_for_family(connection.models, "copilot")
    )
    headers = (
        ARCHESTRA_COPILOT_AGENT,
        (PASSTHROUGH_KEY_HEADER, connection.api_key),
        *connection.headers,
    )
    return connection.copilot_base_url, github_token, models, headers
