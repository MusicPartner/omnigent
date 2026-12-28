"""Deliver a project's managed connection to a harness (fork feature).

A Copilot SDK, Copilot CLI, Claude SDK or Codex SDK session whose project binds a
managed connection carries the routing labels the server sets at create
(``omnigent.project_connection`` and ``omnigent.managed_connection``). At session
init the connection's route source (:func:`prepare_route`) fetches the connection's key
from the credential broker; the runtime keeps the route with the session. Every harness spawn
for the session, including a respawn after a model change, then adds the handoff to the
harness environment: the route itself for Copilot (``omnigent.inner.copilot_provider``), the
connection's Claude or Codex environment for the SDK harnesses
(``omnigent.inner.sdk_connection_handoff``).

A native Claude, Codex or Copilot launch (``omnigent._fork.project_connection_native`` and
``project_connection_copilot``) prepares the same route itself, each time it starts, and gets
its environment from :func:`native_contribution`.

Upstream's provider variables cannot carry the Claude and Codex handoff: they turn a
literal key into a shell command on the CLI's arguments, and hold neither the reporting
headers nor "keep the person's own login".

When the key cannot be fetched the session refuses to start instead of running
on the user's own login.

The connection ranks before the provider the host's setup makes the default. Model access
the agent names itself (``executor.auth``, a Databricks profile, a brokered gateway) or an
inference binding of the harness outranks it only when the project does not enforce it; an
enforced connection refuses such a session. The server says which with the key, so a session
whose server does not say, or cannot be asked, counts as enforced.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent.gateway_models import FAMILY_LABELS, models_for_family
from omnigent.harness_plugins import model_env_keys
from omnigent.inference_config import binding_for_harness, load_runtime_inference_config
from omnigent.inner.copilot_provider import copilot_route, provider_handoff_env, route_family
from omnigent.inner.sdk_connection_handoff import (
    CLAUDE_PROVIDER_MANAGED_ENV,
    SdkConnectionHandoff,
    apply_handoff,
    handoff_env,
    take_handoff,
    without_host_credentials,
)
from omnigent.model_routes import PreparedRoute, RouteRequest, sign_in_adapter
from omnigent.project_connections import (
    ENFORCED_FAMILIES_LABEL_KEY,
    FAMILIES,
    HOST_CONFIGURATION_ENDED,
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    agent_login_refused,
    agent_without_connection,
    ambient_credentials_to_strip,
    harness_family,
    namespaced_harness,
    split_routing_label,
    takes_no_connection,
    without_enforced_connection,
)
from omnigent.runner.managed_connection_delivery import (
    CLAUDE_REQUEST_ENV,
    NETWORK_REDIRECT_ENV,
    ConnectionKeyMissingError,
    DeliveredConnection,
    claude_env,
    claude_model_for,
    claude_settings_env,
    codex_config_overrides,
    codex_env,
    codex_model_entry,
    codex_model_name,
    copilot_passthrough_provider,
    fetch_managed_connection,
    host_network_env,
    person_claude_env,
)
from omnigent.runtime.launch_contributions import (
    TURN_LABEL,
    LaunchContribution,
    LaunchRequest,
    LaunchStage,
    SessionLaunchState,
    building_route,
    session_launch_state,
    session_route_ready,
)

if TYPE_CHECKING:
    import httpx

    from omnigent.inner.claude_model_access import ClaudeModelAccess
    from omnigent.onboarding.provider_config import ProviderEntry
    from omnigent.spec.types import AgentSpec

_logger = logging.getLogger(__name__)

SOURCE_ID = "managed-connection"
# Canonical harness names that run each family: Copilot is the SDK and ACP for
# ``acp:copilot-cli``. The labels are also set for the native harnesses, which fetch
# their own key at launch, so the harness decides.
_FAMILY_HARNESSES: dict[str, frozenset[str]] = {
    "copilot": frozenset({"copilot", "acp"}),
    "claude": frozenset({"claude-sdk"}),
    "codex": frozenset({"codex"}),
}
# What a setup default provider sets for each SDK harness. ``HARNESS_CODEX_MODEL_PROVIDER``
# holds no credential, but the Codex executor ignores a turn's model while it is set.
_SETUP_TRANSPORT_ENVS: dict[str, tuple[str, ...]] = {
    "copilot": (),  # the harness clears its own when it takes the route
    "claude": (
        "HARNESS_CLAUDE_SDK_GATEWAY",
        "HARNESS_CLAUDE_SDK_GATEWAY_HOST",
        "HARNESS_CLAUDE_SDK_GATEWAY_BASE_URL",
        "HARNESS_CLAUDE_SDK_GATEWAY_AUTH_COMMAND",
        "HARNESS_CLAUDE_SDK_GATEWAY_AUTH_REFRESH_INTERVAL_MS",
        "HARNESS_CLAUDE_SDK_DATABRICKS_PROFILE",
        "HARNESS_CLAUDE_SDK_API_KEY_HELPER",
    ),
    "codex": (
        "HARNESS_CODEX_GATEWAY",
        "HARNESS_CODEX_GATEWAY_HOST",
        "HARNESS_CODEX_GATEWAY_BASE_URL",
        "HARNESS_CODEX_GATEWAY_AUTH_COMMAND",
        "HARNESS_CODEX_GATEWAY_AUTH_REFRESH_INTERVAL_MS",
        "HARNESS_CODEX_BROKERED_GATEWAY",
        "HARNESS_CODEX_DATABRICKS_PROFILE",
        "HARNESS_CODEX_MODEL_PROVIDER",
        "HARNESS_CODEX_SIGNER_PROVIDER",
        "HARNESS_CODEX_SIGNER_ENDPOINT",
        "HARNESS_CODEX_MODEL_EGRESS",
    ),
}
_NOT_FETCHED = "The project's connection could not be read for this session. Start it again."


@dataclass(frozen=True)
class _Managed:
    """What the route source keeps of one session's connection."""

    connection_id: str
    delivered: DeliveredConnection | None
    enforced: bool


def _routing(labels: Mapping[str, str] | None) -> tuple[str, str] | None:
    """The ``(family, connection id)`` the session's labels route through, or ``None``."""
    labels = labels or {}
    family, _ = split_routing_label(labels.get(PROJECT_CONNECTION_LABEL_KEY))
    connection_id = labels.get(MANAGED_CONNECTION_LABEL_KEY)
    if family not in _FAMILY_HARNESSES or not connection_id:
        return None
    return family, connection_id


def _runs_family(family: str, harness: str | None, *, unknown: bool = False) -> bool:
    """Whether *harness* runs *family*; *unknown* answers for no harness."""
    if harness is None:
        return unknown
    from omnigent.harness_aliases import canonicalize_harness

    return (canonicalize_harness(harness) or harness) in _FAMILY_HARNESSES[family]


def runs_managed(harness: str | None) -> bool:
    """Whether a session of *harness* gets its managed connection at its spawn."""
    return any(_runs_family(family, harness) for family in _FAMILY_HARNESSES)


def connection_route(
    family: str,
    connection_id: str,
    delivered: DeliveredConnection | None,
    refusal: str | None = None,
    *,
    enforced: bool = True,
) -> PreparedRoute:
    """The session's route over a fetched connection, or its refusal.

    Copilot on a passthrough key has no provider here: its key is the person's GitHub
    token, which is read at each spawn and never kept with the session.

    :param delivered: The fetched connection; ``None`` when it could not be fetched.
    :param refusal: Why it could not be fetched.
    :param enforced: For a refusal, whether the project allows no other model access.
    """
    managed = _Managed(connection_id, delivered, delivered.enforced if delivered else enforced)
    if delivered is None or delivered.subscription or family != "copilot":
        own_login = delivered is not None and delivered.subscription
        return PreparedRoute(
            SOURCE_ID, family, refusal=refusal, own_login=own_login, detail=managed
        )
    route = copilot_route(
        delivered.base_url,
        delivered.api_key,
        models_for_family(delivered.models, family),
        delivered.headers,
    )
    return replace(route, detail=managed)


async def prepare_route(
    request: RouteRequest,
    *,
    fetch: Callable[..., Awaitable[DeliveredConnection]] = fetch_managed_connection,
) -> PreparedRoute | None:
    """Fetch the key of a routed session's connection; never raises.

    A native harness prepares its own route at each launch, so nothing here.

    :param request: The session's init labels and harness.
    :param fetch: The broker fetch (tests inject a fake).
    """
    routed = _routing(request.labels)
    if routed is None or not _runs_family(routed[0], request.harness, unknown=True):
        return None
    return await prepare_connection(request, *routed, fetch=fetch)


async def prepare_connection(
    request: RouteRequest,
    family: str,
    connection_id: str,
    *,
    fetch: Callable[..., Awaitable[DeliveredConnection]],
) -> PreparedRoute:
    """The route over one connection, for every harness; never raises.

    A failure is kept as the route's refusal, which :func:`delivered_connection` raises
    when the harness starts.
    """
    delivered, refusal, enforced = None, None, True
    try:
        if not request.server_url:
            raise ProjectConnectionError(
                "The project's connection can't be used: Omnigent on the host is not connected to "
                "a server. Restart Omnigent there, then start the session again."
            )
        delivered = await fetch(
            connection_id, session_id=request.session_id, server_url=request.server_url
        )
    except ProjectConnectionError as exc:
        refusal = exc.message
        if isinstance(exc, ConnectionKeyMissingError):
            enforced = exc.enforced
        _logger.warning(
            "managed connection for session %s unavailable: %s", request.session_id, exc
        )
    except Exception as exc:  # noqa: BLE001 - its text may hold what the sign-in sent
        refusal = _NOT_FETCHED
        _logger.warning(
            "managed connection for session %s failed: %s", request.session_id, type(exc).__name__
        )
    return connection_route(family, connection_id, delivered, refusal, enforced=enforced)


def _managed(route: PreparedRoute | None, family: str, connection_id: str) -> _Managed:
    """What *route* keeps of *connection_id*; refuses another connection's or family's route."""
    managed = route.detail if route is not None and route.family == family else None
    if not isinstance(managed, _Managed) or managed.connection_id != connection_id:
        raise ProjectConnectionError(_NOT_FETCHED)
    return managed


def delivered_connection(
    route: PreparedRoute | None, family: str, connection_id: str
) -> DeliveredConnection:
    """The connection *route* fetched for a launch of *family*.

    :raises ProjectConnectionError: The route's refusal, or that nothing was fetched.
    """
    delivered = _managed(route, family, connection_id).delivered
    if delivered is None:
        raise ProjectConnectionError((route.refusal if route else None) or _NOT_FETCHED)
    return delivered


def _copilot_handoff(
    route: PreparedRoute, delivered: DeliveredConnection, requested: str | None
) -> tuple[dict[str, str], str | None]:
    """The Copilot handoff and model; a passthrough key's provider takes this host's GitHub
    sign-in. The harness itself gives a requested model the connection's name."""
    if delivered.subscription:
        adapter = sign_in_adapter("copilot")
        token = adapter.token() if adapter is not None else None
        route = copilot_route(
            *copilot_passthrough_provider(delivered, token.token if token else None)
        )
    return provider_handoff_env(route), requested or route_family(route).default_model


def _sdk_handoff(
    family: str, delivered: DeliveredConnection, requested: str | None
) -> tuple[dict[str, str], str | None]:
    """The Claude SDK or Codex SDK handoff, and the connection's name for the model."""
    offered = models_for_family(delivered.models, family)
    if family == "claude":
        model = claude_model_for(delivered, requested)
        # A settings file's ``env`` replaces the process environment, the connection's key too.
        pinned = claude_settings_env(delivered)
        env = claude_env(delivered)
        if not delivered.subscription:
            # Claude Code then takes these from its process environment only. The empty values
            # are for a version that does not know the switch.
            pinned |= dict.fromkeys(CLAUDE_REQUEST_ENV, "")
            del pinned["ANTHROPIC_AUTH_TOKEN"]
            env = {**person_claude_env(delivered), **env, CLAUDE_PROVIDER_MANAGED_ENV: "1"}
        handoff = handoff_env("claude", env, settings_env=pinned, models=offered)
    else:
        entry = codex_model_entry(delivered, requested)
        model = codex_model_name(delivered, entry) if entry else None
        handoff = handoff_env(
            "codex",
            codex_env(delivered),
            config_overrides=tuple(codex_config_overrides(delivered, model_pick=requested)),
            models=[{**m, "id": codex_model_name(delivered, m)} for m in offered],
        )
    return handoff, model


def _explicit_choice(request: LaunchRequest) -> str | None:
    """The model access named instead of the connection, or ``None``; a setup default is none."""
    executor = getattr(request.spec, "executor", None)
    if executor is None:
        return None
    config = getattr(executor, "config", None) or {}
    if getattr(executor, "auth", None) is not None:
        return "The agent's executor.auth"
    if getattr(executor, "profile", None) or config.get("profile"):
        return "The agent's Databricks profile"
    if request.harness == "codex" and config.get("broker_gateway") is True:
        return "The agent's brokered gateway"
    # An ACP agent's binding only limits its models; it configures no sign-in.
    if request.harness != "acp" and binding_for_harness(
        load_runtime_inference_config(), request.harness
    ):
        return f"The host's inference binding for {request.harness}"
    return None


def _conflict(explicit: str, *, enforced: bool) -> ProjectConnectionError:
    """The refusal of a session whose *explicit* model access cannot replace the connection."""
    if enforced:
        required = ", which the project requires"
        remedy = 'turn off "Require this connection" in the project\'s settings'
        # An older server does not report that it is off.
        note = " If it is already off, update the Omnigent server."
    else:
        # The agent program signs in by itself, so neither choice would hold.
        required = ""
        remedy = "run the agent in a project without a connection"
        note = ""
    return ProjectConnectionError(
        f"{explicit} can't be used together with the project's connection{required}. Remove it, "
        f"or {remedy}, then start the session again.{note}"
    )


def copilot_connection_applies(spec: AgentSpec) -> bool:
    """Whether the Copilot spawn being built runs on its session's connection.

    The host's own Copilot setup (provider and stored token) is then not used. An
    unenforced connection gives way to named model access.
    """
    route = building_route.get()
    managed = route.detail if route is not None and route.family == "copilot" else None
    if not isinstance(managed, _Managed):
        return False
    request = LaunchRequest(LaunchStage.WORKER_SPAWN, "copilot", "copilot", None, None, spec=spec)
    return managed.enforced or _explicit_choice(request) is None


def wrap_copilot_provider(
    original: Callable[[AgentSpec], ProviderEntry | None],
) -> Callable[[AgentSpec], ProviderEntry | None]:
    """Let a session's Copilot connection stand in for the provider the host is set to use.

    The host's provider would otherwise be read, and could refuse the spawn, before the
    handoff replaces it.
    """

    @functools.wraps(original)
    def provider(spec: AgentSpec) -> ProviderEntry | None:
        return None if copilot_connection_applies(spec) else original(spec)

    return provider


def _refuse_own_login(request: LaunchRequest, routed: str | None) -> None:
    """Refuse a spawn that would leave its project's connection for the host's own login.

    An agent's harness can change after its session was created, and a project can start to
    enforce a connection later.

    :param routed: The family of the session's connection, which the harness does not run.
    :raises ProjectConnectionError: For a session with a connection, or in a project that
        enforces one for this harness.
    """
    executor = getattr(request.spec, "executor", None)
    harness = namespaced_harness(request.requested_harness, executor)
    if routed is not None:
        # A project that requires a connection refuses a new session with such an agent too.
        which = "another" if takes_no_connection(harness) else "this"
        raise ProjectConnectionError(
            f"This session uses the project's {FAMILY_LABELS[routed]} connection, which its agent "
            f"can't use. Start a new session with {which} agent."
        )
    stamped = (request.labels or {}).get(ENFORCED_FAMILIES_LABEL_KEY, "").split(",")
    enforced = [family for family in FAMILIES if family in stamped]
    family = harness_family(harness)
    # As at creation: an ACP agent without a connection of its own could run any model.
    if family is not None and family in enforced:
        own_login = getattr(executor, "auth", None) is not None
        raise (agent_login_refused if own_login else without_enforced_connection)(family)
    if enforced and family is None and request.harness == "acp":
        raise agent_without_connection(enforced)


def spawn_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """The connection handoff for a routed session's harness spawn; ``None`` when unrouted.

    Other model access that is named drops the route of a connection the project does not enforce.

    Only the proxy and CA settings of the host's operator and of the person's own Claude
    settings may reach a managed session.

    :raises ProjectConnectionError: When the session is routed but has no key, names
        model access that an enforced connection or its harness does not allow, or would
        run on the host's own login instead.
    """
    if request.harness.endswith("-native"):
        return None  # its own launch checks the connection
    routed = _routing(request.labels)
    if routed is None or not _runs_family(routed[0], request.harness):
        _refuse_own_login(request, routed[0] if routed else None)
        return None
    family, connection_id = routed
    enforced = _managed(request.route, family, connection_id).enforced
    explicit = _explicit_choice(request)
    if explicit is not None and not enforced:
        if request.harness == "acp":
            raise _conflict(explicit, enforced=False)
        _logger.info(
            "session %s does not use its project's managed connection: %s applies",
            request.session_id,
            explicit,
        )
        return LaunchContribution(drops_route=True)
    delivered = delivered_connection(request.route, family, connection_id)
    if explicit is not None:
        raise _conflict(explicit, enforced=True)
    # Upstream's builder falls back to the default model of the host's own provider, which this
    # session does not use: only a model somebody chose is asked of the connection.
    model_env = model_env_keys()[request.harness]
    if family == "copilot":
        # Not from the environment: the host provider's alias has already replaced the name there.
        assert request.route is not None  # it delivered the connection
        handoff, model = _copilot_handoff(request.route, delivered, request.chosen_model)
    else:
        requested = (request.env or {}).get(model_env) if request.chosen_model else None
        handoff, model = _sdk_handoff(family, delivered, requested)
    env = {
        **{name: value for name, value in host_network_env().items() if value},
        # Empty rather than removed: a worker also inherits the runner's environment.
        **dict.fromkeys(_SETUP_TRANSPORT_ENVS[family], ""),
        **handoff,
    }
    # An ACP agent's model never comes from a default provider: the builder's choice stays.
    if request.harness != "acp":
        # Also empty: only a value that is present counts as a changed model and starts a worker.
        env[model_env] = model or ""
    elif model_env not in (request.env or {}):
        env[model_env] = ""  # not the host's own, which the gateway would be asked for
    return LaunchContribution(env=env, env_unset=frozenset({*NETWORK_REDIRECT_ENV, *env}))


async def _state_for_tools(
    session_id: str, server_client: httpx.AsyncClient | None
) -> SessionLaunchState | None:
    """What the session may use now; ``None`` when nothing routes or restricts it."""
    known = session_launch_state(session_id)
    if known is not None:
        # The last rule the server named counts; only an unread one is asked for again.
        turn = known.labels
    elif server_client is None:
        return None  # the turn that calls the tool found no source for the session
    else:
        # A person's terminal can start without an init, which would have brought the labels.
        from omnigent.runner.native.orchestration import _fetch_native_launch_snapshot

        snapshot = await _fetch_native_launch_snapshot(
            server_client=server_client, session_id=session_id, runtime_label=TURN_LABEL
        )
        turn = snapshot.get("labels") or {}
        if _routing(turn) is None and not turn.get(ENFORCED_FAMILIES_LABEL_KEY):
            return None
    return await session_route_ready(session_id, "claude-sdk", server_client, turn)


#: The session whose tool or terminal asks for model access, and the client of its server.
_asking: ContextVar[tuple[str, httpx.AsyncClient | None, asyncio.AbstractEventLoop] | None] = (
    ContextVar("connection_asking_session", default=None)
)


@contextlib.contextmanager
def _asks(session_id: str | None, server_client: httpx.AsyncClient | None) -> Iterator[None]:
    asking = (session_id, server_client, asyncio.get_running_loop()) if session_id else None
    token = _asking.set(asking)
    try:
        yield
    finally:
        _asking.reset(token)


def wrap_execute_os_env_tool(original: Callable[..., Awaitable[str]]) -> Callable[..., Any]:
    """Let the model access of a ``sys_os_*`` tool see which session it is for."""

    @functools.wraps(original)
    async def execute(tool_name: str, args: Any, **options: Any) -> str:
        with _asks(options.get("conversation_id"), None):
            return await original(tool_name, args, **options)

    return execute


def wrap_register_routes(original: Callable[..., None]) -> Callable[..., None]:
    """Let the model access of a terminal see its session.

    The runner has just given its terminal registry the resolver, and names its client here.
    """

    @functools.wraps(original)
    def register_routes(app: Any, **options: Any) -> None:
        from omnigent.runtime import _globals

        terminals = _globals._terminal_registry
        resolver = terminals.model_access_resolver if terminals is not None else None
        if terminals is not None and resolver is not None:

            async def resolve(session_id: str, cwd: Path) -> ClaudeModelAccess | None:
                with _asks(session_id, options["server_client"]):
                    return await resolver(session_id, cwd)

            terminals.model_access_resolver = resolve
        original(app, **options)

    return register_routes


def wrap_claude_terminal_model_access(original: Callable[..., Any]) -> Callable[..., Any]:
    """Give a Claude SDK session's sandboxed tools and terminals its worker's model access.

    That is the access of the session's connection, else the host's own. Upstream calls this
    in a thread, so the session's loop is free to fetch the connection.
    """
    from omnigent.harness_aliases import is_claude_sdk_harness_name

    @functools.wraps(original)
    def access(
        spec: AgentSpec,
        *,
        bundle_dir: Path | None = None,
        effective_harness: str | None = None,
        cwd: str | Path | None = None,
    ) -> ClaudeModelAccess | None:
        asking = _asking.get()
        harness = effective_harness or spec.executor.harness_kind
        if asking is not None and is_claude_sdk_harness_name(harness):
            session_id, server_client, loop = asking
            state = asyncio.run_coroutine_threadsafe(
                _state_for_tools(session_id, server_client), loop
            ).result()
            handoff = _worker_handoff(session_id, spec, state) if state is not None else None
            if handoff is not None:
                return _connection_access(handoff, spec, bundle_dir, cwd)
        return original(spec, bundle_dir=bundle_dir, effective_harness=effective_harness, cwd=cwd)

    return access


def _worker_handoff(
    session_id: str, spec: AgentSpec, state: SessionLaunchState
) -> SdkConnectionHandoff | None:
    """The connection that a Claude SDK worker of this session would get now.

    :raises ProjectConnectionError: When that worker could not start either.
    """
    stage, harness = LaunchStage.WORKER_SPAWN, "claude-sdk"
    contribution = spawn_contribution(
        LaunchRequest(
            stage, harness, harness, session_id, {}, spec, None, state.labels, state.route
        )
    )
    return take_handoff(dict(contribution.env)) if contribution else None


def _connection_access(
    handoff: SdkConnectionHandoff,
    spec: AgentSpec,
    bundle_dir: Path | None,
    cwd: str | Path | None,
) -> ClaudeModelAccess:
    """``claude_terminal_model_access`` with the connection in place of the host's credentials."""
    from omnigent.inner.claude_model_access import HELPER_ENV, resolve_claude_model_access
    from omnigent.inner.claude_sdk_executor import (
        _claude_user_settings_env_with_sources,
        _resolve_sandbox_cwd,
    )
    from omnigent.runtime.workflow import _build_claude_sdk_spawn_env

    config = {**spec.executor.config, "harness": "claude-sdk"}
    worker = _build_claude_sdk_spawn_env(
        replace(spec, executor=replace(spec.executor, config=config))
    )
    folder = _resolve_sandbox_cwd(
        str(cwd) if cwd is not None else spec.os_env.cwd if spec.os_env else None
    )
    settings_env, sources, _ = _claude_user_settings_env_with_sources(str(folder))
    env = dict(os.environ)
    apply_handoff(env, handoff)
    env.update(without_host_credentials(settings_env, handoff.settings_env))
    env.pop(HELPER_ENV, None)  # a key helper outranks every token
    return resolve_claude_model_access(
        env,
        cwd=folder,
        source_paths=sources,
        # The sandbox drops the host's own credentials too, whatever they are named.
        source_env_names=frozenset(json.loads(worker["HARNESS_CLAUDE_SDK_CREDENTIAL_ENV_NAMES"])),
    ).with_bundle_sources(bundle_dir)


def native_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """The environment of a routed native launch; ``None`` when unrouted.

    The family's ambient credentials go, and the managed connection's gateway and key take
    their place. A connection on the person's own login keeps the login's token variable.
    Copilot gets the handoff that :mod:`omnigent._fork.copilot_routes` turns into the CLI's own
    variables.

    :raises ProjectConnectionError: When the managed connection has no key, or the session
        started on the host's own harness configuration, which routes nothing anymore.
    """
    labels = request.labels or {}
    project = labels.get(PROJECT_CONNECTION_LABEL_KEY)
    connection_id = labels.get(MANAGED_CONNECTION_LABEL_KEY)
    if not project and not connection_id:
        return None
    family = request.harness.removesuffix("-native")
    if family == "copilot" and split_routing_label(project)[0] != family:
        # The labels of the harness the session ran before; its launch checked the project.
        return None
    if not connection_id:
        # Not on the host's login instead: only the server knows whether the project enforces.
        raise ProjectConnectionError(HOST_CONFIGURATION_ENDED)
    delivered = delivered_connection(request.route, family, connection_id)
    if family == "copilot":
        assert request.route is not None  # it delivered the connection
        env, _ = _copilot_handoff(request.route, delivered, None)
    else:
        env = claude_env(delivered) if family == "claude" else codex_env(delivered)
    unset = set(ambient_credentials_to_strip(project))
    if delivered.subscription:
        unset.discard("CLAUDE_CODE_OAUTH_TOKEN")
    return LaunchContribution(env=env, env_unset=frozenset(unset))
