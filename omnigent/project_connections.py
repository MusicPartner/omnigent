"""Project connections: a project names the model access of its sessions.

A connection is stored in the project's config under ``connections``, one per
harness family (``claude``, ``codex`` or ``copilot``). It names a server-managed
connection, whose key reaches the harness through the credential broker;
Omnigent stores the reference, never a key. Copilot takes it as a BYOK provider
(the Copilot SDK, the Copilot CLI agent ``acp:copilot-cli`` and native Copilot), and a
session without one uses the user's GitHub Copilot sign-in.

A stored binding to a Codex profile or a Claude settings file on the host
(``source: harness-native``) still parses, but routes nothing: ``enforce``
refuses a new session, and without it the session runs on the host's own login
and carries a note. No such binding can be saved.

Precedence at session start, highest first: the agent's explicit
``executor.auth`` (native Copilot never applies it), the project's connection, the
host default. On an SDK harness, other model access the agent names or an inference
binding wins over a managed connection that is not enforced and conflicts with an
enforced one. Under
``enforce`` a session whose harness cannot apply the connection refuses to
start instead of running on another credential.

The whole feature sits behind the ``project_connections`` release feature
(``OMNIGENT_FEATURES=project_connections``); the server answers as upstream
while it is off.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, LiteralString, TypeGuard, cast

from fastapi import Request

from omnigent.acp_builtin_agents import builtin_acp_harness, builtin_started_by
from omnigent.errors import HarnessConfigurationError
from omnigent.inner.copilot_provider import refused_copilot_option
from omnigent.model_routes import USE_AGENT_ELSEWHERE
from omnigent.server.feature_flags import Feature

if TYPE_CHECKING:
    import logging

    from omnigent.entities import Agent
    from omnigent.runtime.agent_cache import AgentCache
    from omnigent.spec.types import AgentSpec
    from omnigent.stores.project_store import ProjectStore

CONNECTIONS_KEY = "connections"

#: The config of a project ``PATCH`` that omits ``connections``: the store's update
#: of that very config object keeps the stored value, in the transaction that writes it.
#: Any other update, later in the same request or not, is left alone.
KEEP_STORED_CONNECTIONS: ContextVar[Mapping[str, Any] | None] = ContextVar(
    "keep_stored_connections", default=None
)
SOURCE_HARNESS_NATIVE = "harness-native"
SOURCE_MANAGED = "managed"
#: Server config key: every new top-level session must name a project.
PROJECT_REQUIRED_KEY = "project_required"

HarnessFamily = Literal["claude", "codex", "copilot"]
FAMILIES: tuple[HarnessFamily, ...] = ("claude", "codex", "copilot")

# Harnesses that run the session's launch arguments.
_NATIVE_HARNESSES: dict[str, HarnessFamily] = {
    "claude-native": "claude",
    "codex-native": "codex",
    "copilot-native": "copilot",
}
# The Claude and Codex SDK harnesses take a managed connection through their
# environment (``omnigent.inner.sdk_connection_handoff``).
_SDK_HARNESSES: dict[str, HarnessFamily] = {"claude-sdk": "claude", "codex": "codex"}
# Harnesses that take a managed connection as a BYOK provider: the Copilot SDK
# through its session ``provider``, the Copilot CLI over ACP through its
# ``COPILOT_PROVIDER_*`` environment (see ``omnigent.inner.copilot_provider``).
_PROVIDER_HARNESSES: dict[str, HarnessFamily] = {
    "copilot": "copilot",
    "acp:copilot-cli": "copilot",
}

# The CLI flags that pick a model account of the harness's own.
_SELECTOR_FLAGS = {"codex": ("--profile", "-p"), "claude": ("--settings",)}
# The CLI flags an enforced connection refuses: another account or provider, or a session
# that runs in the vendor's cloud or desktop app on the person's own login. Copilot has a
# list of what it may get instead (``refused_copilot_option``).
_REFUSED_FLAGS = {
    "codex": (*_SELECTOR_FLAGS["codex"], "--oss", "--cloud"),
    "claude": (
        *_SELECTOR_FLAGS["claude"],
        "--cloud",
        "--remote",
        "--teleport",
        "--environment",
        "--desktop",
    ),
}
# What a stored binding without a managed connection names, by family.
_HOST_REFERENCE = {
    "codex": "a Codex profile",
    "claude": "a Claude settings file",
    "copilot": "a harness configuration",
}

_CONNECTION_FIELDS = {
    "source",
    "codex_profile",
    "claude_settings",
    "enforce",
    "models",
    "isolate_config",
    "connection_id",
}
_CONNECTION_ID = re.compile(r"^[0-9a-f]{32}$")


class ProjectConnectionError(HarnessConfigurationError):
    """A project connection is invalid, or cannot be applied to a session.

    As a harness configuration error, its text reaches the person when a turn cannot start.
    """

    def __init__(self, message: str) -> None:
        """
        :param message: The reason, shown to the user as is.
        """
        # Its texts are Omnigent's own; some name a connection, so none is a literal.
        super().__init__(cast(LiteralString, message))


@dataclass(frozen=True)
class ProjectConnection:
    """One harness family's model access for a project.

    :param family: ``"claude"``, ``"codex"`` or ``"copilot"``.
    :param enforce: Refuse to start rather than fall back to another credential.
    :param connection_id: Id of a server-managed connection; its key reaches the
        harness through the credential broker, never through the project. ``None`` for a
        stored binding to the host's own harness configuration, which routes nothing.
    """

    family: HarnessFamily
    enforce: bool = True
    connection_id: str | None = None

    @property
    def managed(self) -> bool:
        """Whether this binds a server-managed connection."""
        return self.connection_id is not None

    def as_config(self) -> dict[str, Any]:
        """The stored form of a managed binding, as kept under the project's ``connections``."""
        return {
            "source": SOURCE_MANAGED,
            "enforce": self.enforce,
            # A routed session always gets its own config directory.
            "isolate_config": True,
            "connection_id": self.connection_id,
        }


def _resolved_harness(harness: str | None) -> str | None:
    """The harness id the runner dispatches, keeping ``acp:<slug>`` (its slug names the agent).

    An executor type such as ``claude_sdk`` runs as ``claude-sdk``, like the runner's dispatch.
    """
    from omnigent.harness_aliases import canonicalize_harness
    from omnigent.runner.routing import _EXECUTOR_TYPE_TO_HARNESS

    if harness is None or harness.startswith("acp:"):
        return harness
    return canonicalize_harness(_EXECUTOR_TYPE_TO_HARNESS.get(harness, harness))


def harness_family(harness: str | None) -> HarnessFamily | None:
    """The connection family of a harness name, or ``None`` when it has none.

    :param harness: A harness name or alias, e.g. ``"claude-native"``, ``"claude"``
        or ``"github-copilot"``.
    """
    harness = builtin_acp_harness(harness) or _resolved_harness(harness)
    if harness is None:
        return None
    return (
        _NATIVE_HARNESSES.get(harness)
        or _SDK_HARNESSES.get(harness)
        or _PROVIDER_HARNESSES.get(harness)
    )


def namespaced_harness(harness: str | None, executor: object | None) -> str | None:
    """Restore the ``acp:<slug>`` id that canonicalizing a spec's harness drops.

    The connection family of an ACP agent depends on its slug, e.g.
    ``acp:copilot-cli``; the canonical harness is just ``acp``. An agent embedded in
    the spec is what its command starts, whatever slug the spec declares.

    :param harness: The session's harness, canonical or not.
    :param executor: The agent spec's executor, or ``None``.
    """
    if harness is None or harness.partition(":")[0] != "acp":
        return harness
    config = getattr(executor, "config", None)
    if isinstance(config, dict) and isinstance(agent := config.get("acp_agent"), dict):
        start = builtin_started_by(str(agent.get("command")))
        return f"acp:{start[0].slug}" if start else "acp"
    if harness != "acp":
        return harness
    declared = config.get("harness") if isinstance(config, dict) else None
    return declared if isinstance(declared, str) and declared.startswith("acp:") else harness


def _is_family(family: str) -> TypeGuard[HarnessFamily]:
    return family in FAMILIES


def _unknown_family(family: str) -> ProjectConnectionError:
    return ProjectConnectionError(
        f"Unknown harness family {family!r}; use {', '.join(FAMILIES[:-1])} or {FAMILIES[-1]}"
    )


def parse_connection(family: str, raw: object) -> ProjectConnection:
    """Validate one stored or submitted connection.

    :param family: ``"claude"``, ``"codex"`` or ``"copilot"`` (managed only).
    :param raw: The connection mapping, e.g.
        ``{"source": "managed", "connection_id": "0123456789abcdef0123456789abcdef"}``.
    :returns: The connection; not :attr:`~ProjectConnection.managed` for a stored binding
        to the host's own harness configuration, whose other fields are not read.
    :raises ProjectConnectionError: On an unknown family, field or source, or a
        missing or malformed connection id.
    """
    if not _is_family(family):
        raise _unknown_family(family)
    if not isinstance(raw, Mapping):
        raise ProjectConnectionError(f"The {family} connection must be an object")
    unknown = set(raw) - _CONNECTION_FIELDS
    if unknown:
        raise ProjectConnectionError(
            f"Unknown {family} connection field {sorted(unknown)[0]!r}. A project stores the "
            "id of a managed connection, never keys."
        )
    source = raw.get("source", SOURCE_HARNESS_NATIVE)
    if family == "copilot" and source != SOURCE_MANAGED:
        raise ProjectConnectionError(
            f"A {family} connection must be a managed connection: Copilot has no "
            "configuration file a project could name, and without a connection its "
            "sessions use the user's GitHub Copilot sign-in."
        )
    enforce = raw.get("enforce", True)
    if not isinstance(enforce, bool):
        raise ProjectConnectionError("enforce must be true or false")
    connection_id = raw.get("connection_id")
    if source == SOURCE_HARNESS_NATIVE and connection_id is None:
        return ProjectConnection(family, enforce=enforce)
    if source != SOURCE_MANAGED:
        raise ProjectConnectionError(
            f"Unsupported {family} connection source {source!r}; use {SOURCE_MANAGED}"
        )
    if not isinstance(connection_id, str) or not _CONNECTION_ID.match(connection_id):
        raise ProjectConnectionError("connection_id must be the id of a managed connection")
    if raw.get("codex_profile") is not None or raw.get("claude_settings") is not None:
        raise ProjectConnectionError(
            f"A managed {family} connection cannot also name a profile or settings file"
        )
    return ProjectConnection(family, enforce=enforce, connection_id=connection_id)


def refuse_new_host_binding(config: Mapping[str, Any] | None, family: str, raw: object) -> None:
    """Refuse to save a binding to the host's own harness configuration.

    The one *config* already stores may be sent back unchanged.

    :param config: The project's stored config.
    :param family: ``"claude"`` or ``"codex"``.
    :param raw: The binding to save, not a managed one.
    :raises ProjectConnectionError: When *config* does not store *raw*.
    """
    stored = (config or {}).get(CONNECTIONS_KEY)
    if isinstance(stored, Mapping) and stored.get(family) == raw:
        return
    raise ProjectConnectionError(
        f"A project cannot use {_HOST_REFERENCE[family]} on the host. Bind a managed {family} "
        "connection instead; create one under Settings > Model connections."
    )


def host_configuration_ended(family: str) -> str:
    """Why a session that started on the host's own harness configuration cannot start again.

    :param family: ``"claude"`` or ``"codex"``.
    """
    return (
        f"This session started on {_HOST_REFERENCE[family]} on the host that its project named. "
        "Projects no longer support that, so the session cannot start again. Bind a managed "
        f"{family} connection in the project's settings, or remove the stored one, and start a "
        "new session."
    )


def _host_configuration_unused(family: str) -> str:
    return (
        f"The project's {family} connection names {_HOST_REFERENCE[family]} on the host, which "
        "projects no longer support"
    )


def connections_from_config(config: Mapping[str, Any] | None) -> dict[str, ProjectConnection]:
    """Parse the connections of a project config; an absent block is empty.

    :param config: The project's ``config`` object.
    :raises ProjectConnectionError: When the block is malformed.
    """
    raw = (config or {}).get(CONNECTIONS_KEY)
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ProjectConnectionError("connections must be an object keyed by harness family")
    return {family: parse_connection(family, value) for family, value in raw.items()}


def with_connection(config: Mapping[str, Any] | None, family: str, raw: object) -> dict[str, Any]:
    """A copy of *config* with the *family* connection set (validated).

    :param config: The project's current config.
    :param family: ``"claude"``, ``"codex"`` or ``"copilot"``.
    :param raw: The connection mapping to store.
    :raises ProjectConnectionError: When *raw* is malformed, or binds no managed connection
        and is not what *config* stores.
    """
    connection = parse_connection(family, raw)
    updated = dict(config or {})
    if not connection.managed:
        refuse_new_host_binding(config, family, raw)
        return updated
    updated[CONNECTIONS_KEY] = {
        **dict(updated.get(CONNECTIONS_KEY) or {}),
        family: connection.as_config(),
    }
    return updated


def without_connection(config: Mapping[str, Any] | None, family: str) -> dict[str, Any]:
    """A copy of *config* with the *family* connection removed.

    :param config: The project's current config.
    :param family: ``"claude"`` or ``"codex"``.
    """
    if not _is_family(family):
        raise _unknown_family(family)
    updated = dict(config or {})
    remaining = {k: v for k, v in dict(updated.get(CONNECTIONS_KEY) or {}).items() if k != family}
    if remaining:
        updated[CONNECTIONS_KEY] = remaining
    else:
        updated.pop(CONNECTIONS_KEY, None)
    return updated


def connections_enabled(request: Request) -> bool:
    """Whether the ``project_connections`` release feature is on for this server."""
    return connections_enabled_in(request.app.state)


def connections_enabled_in(app_state: object | None) -> bool:
    """Whether the ``project_connections`` feature is on, from the app state.

    :param app_state: The server's ``app.state``, or ``None`` (off).
    """
    flags = getattr(app_state, "feature_flags", None)
    return flags is not None and flags.enabled(Feature.PROJECT_CONNECTIONS)


def project_required_in(app_state: object | None) -> bool:
    """Whether new top-level sessions must name a project, from the app state.

    :param app_state: The server's ``app.state``, or ``None`` (not required).
    """
    return connections_enabled_in(app_state) and bool(
        getattr(app_state, "project_required", False)
    )


def project_required_from_config(config: Mapping[str, Any]) -> bool:
    """Read ``project_required`` from the server config; absent means not required.

    :param config: The resolved server config, e.g. ``{"project_required": True}``.
    :raises ValueError: When the value is not a boolean.
    """
    value = config.get(PROJECT_REQUIRED_KEY, False)
    if not isinstance(value, bool):
        raise ValueError(f"{PROJECT_REQUIRED_KEY} must be true or false")
    return value


def project_required(request: Request) -> bool:
    """Whether new sessions must name a project: the config key, while connections are on."""
    return project_required_in(request.app.state)


def require_project_if_configured(
    project_id: str | None, *, is_child: bool, required: bool
) -> None:
    """Refuse a new top-level session without a project when the server requires one.

    :param project_id: The project the session is filed in, or ``None``.
    :param is_child: A sub-agent or worker session, which inherits its parent's project.
    :param required: Whether the server requires a project, from :func:`project_required`.
    :raises ProjectConnectionError: When a project is required and none was named.
    """
    if project_id is None and not is_child and required:
        raise ProjectConnectionError(
            "This server requires a project for every new session; choose a project."
        )


def split_selector_args(args: Sequence[str], family: str) -> tuple[list[str], list[str]]:
    """Take the flags that pick a model account of the harness's own out of CLI args.

    Claude Code honours only the last ``--settings``, so a launch merges these
    values into the settings Omnigent generates instead of passing both.

    :param args: Harness CLI args, e.g. ``["--model", "opus", "--settings", "/p/s.json"]``.
    :param family: ``"claude"`` (``--settings``) or ``"codex"`` (``--profile``/``-p``);
        ``"copilot"`` has no such flag.
    :returns: ``(remaining_args, selector_values)``, values in the order given.
    """
    flags = _SELECTOR_FLAGS.get(family, ())
    remaining: list[str] = []
    values: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            remaining.extend(args[index:])
            break
        if arg in flags and index + 1 < len(args):
            values.append(args[index + 1])
            index += 2
            continue
        flag, equals, value = arg.partition("=")
        if equals and flag.startswith("--") and flag in flags:
            values.append(value)
        else:
            remaining.append(arg)
        index += 1
    return remaining, values


def _load_settings_value(value: str) -> dict[str, Any]:
    text = value.strip()
    try:
        if text.startswith("{"):
            parsed = json.loads(text)
        else:
            parsed = json.loads(Path(text).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ProjectConnectionError(
            f"The Claude settings file {value!r} cannot be read as JSON: {exc}"
        ) from exc
    if not isinstance(parsed, dict):
        raise ProjectConnectionError(f"The Claude settings {value!r} must be a JSON object")
    return parsed


def merge_claude_settings(
    omnigent_settings: Mapping[str, Any], settings_values: Sequence[str]
) -> dict[str, Any]:
    """Merge settings files or JSON given with ``--settings`` into Omnigent's settings.

    The given settings supply their own values (``env``, ``model``, gateway keys);
    where both set a key, Omnigent's wins. Hook lists are combined per event
    (the given hooks first) so both run; ``permissions`` merge key by key.

    :param omnigent_settings: The settings Omnigent generates for the session.
    :param settings_values: ``--settings`` values: a file path or an inline JSON object.
    :raises ProjectConnectionError: When a value cannot be read as a JSON object.
    """
    merged: dict[str, Any] = {}
    for value in settings_values:
        merged.update(_load_settings_value(value))
    result = {**merged, **omnigent_settings}
    for key in ("hooks", "permissions"):
        theirs, ours = merged.get(key), omnigent_settings.get(key)
        if not isinstance(theirs, dict) or not isinstance(ours, dict):
            continue
        combined = {**theirs, **ours}
        if key == "hooks":
            for event, entries in theirs.items():
                if isinstance(entries, list) and isinstance(ours.get(event), list):
                    combined[event] = [*entries, *ours[event]]
        result[key] = combined
    return result


#: Session label naming the harness family whose project connection routes the session.
PROJECT_CONNECTION_LABEL_KEY = "omnigent.project_connection"
#: Session label holding why the session does not run on its project's connection.
PROJECT_CONNECTION_NOTE_LABEL_KEY = "omnigent.project_connection_note"
#: Label the server adds to a session's init envelope only: the families its project enforces.
ENFORCED_FAMILIES_LABEL_KEY = "omnigent.project_connection_enforced"
#: That label's value when the server could not read the project.
ENFORCED_FAMILIES_UNREAD = "unknown"

#: Claude Code's provider switches: one that is on sends every request to that provider's
#: own ``*_BASE_URL``, which Claude Code reads only then.
CLAUDE_PROVIDER_SWITCHES = (
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS",
    "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD",
    "CLAUDE_CODE_USE_MANTLE",
)

#: Claude Code endpoint and provider switches: any of them sends a session's
#: requests, and its connection's key, somewhere other than the connection says.
CLAUDE_ENDPOINT_ENV = (
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_CUSTOM_HEADERS",
    *CLAUDE_PROVIDER_SWITCHES,
)

# Model credentials and endpoints the harness would otherwise pick up from its
# environment. A routed session takes both from its connection, so these are removed.
_AMBIENT_CREDENTIALS: dict[str, tuple[str, ...]] = {
    "claude": (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        *CLAUDE_ENDPOINT_ENV,
    ),
    "codex": ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"),
    "copilot": (
        "COPILOT_GITHUB_TOKEN",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        # The CLI's own names for a token it was given.
        "GITHUB_COPILOT_GITHUB_TOKEN",
        "GITHUB_COPILOT_AGENT_GITHUB_TOKEN",
    ),
}


def routed_family(
    *,
    project_config: Mapping[str, Any] | None,
    harness: str | None,
    executor_auth: object | None,
) -> HarnessFamily | None:
    """The family of the managed connection that routes this session, or ``None``.

    :param project_config: The project's ``config`` object.
    :param harness: The session's harness, e.g. ``"claude-native"``.
    :param executor_auth: The agent's ``executor.auth``, or ``None``.
    """
    family = harness_family(harness)
    if family is None or executor_auth is not None:
        return None
    connection = connections_from_config(project_config).get(family)
    return family if connection is not None and connection.managed else None


#: Session label naming the managed connection whose key the runner fetches at start.
MANAGED_CONNECTION_LABEL_KEY = "omnigent.managed_connection"


def managed_connection_id(
    project_config: Mapping[str, Any] | None, family: HarnessFamily | None
) -> str | None:
    """The managed connection a project binds for *family*, or ``None``.

    :param project_config: The project's ``config`` object.
    :param family: ``"claude"`` or ``"codex"``.
    """
    connection = connections_from_config(project_config).get(family) if family else None
    return connection.connection_id if connection is not None else None


def ambient_credentials_to_strip(label_value: str | None) -> tuple[str, ...]:
    """Environment variable names to remove from a routed session's harness.

    :param label_value: The session's :data:`PROJECT_CONNECTION_LABEL_KEY` label,
        e.g. ``"claude"``; ``None`` or an unknown value strips nothing.
    """
    family, _ = split_routing_label(label_value)
    return _AMBIENT_CREDENTIALS.get(family or "", ())


_ISOLATED_SUFFIX = "+isolated"


def routing_label(family: HarnessFamily) -> str:
    """The :data:`PROJECT_CONNECTION_LABEL_KEY` value of a session routed by *family*."""
    return f"{family}{_ISOLATED_SUFFIX}"


def split_routing_label(label_value: str | None) -> tuple[str | None, bool]:
    """Read a routing label as ``(family, isolate_config)``; ``(None, False)`` when unrouted.

    :param label_value: The session's label value, e.g. ``"claude+isolated"``.
    """
    if not isinstance(label_value, str):
        return None, False
    family, _, suffix = label_value.partition("+")
    if family not in FAMILIES:
        return None, False
    return family, suffix == _ISOLATED_SUFFIX.lstrip("+")


def _found_flag(args: Sequence[str], flags: Sequence[str]) -> str | None:
    """The first of *flags* that *args* use, also as ``--flag=value`` or ``-fvalue``."""
    for arg in args:
        if arg == "--":
            break
        for flag in flags:
            if arg == flag or arg.startswith(f"{flag}=" if flag.startswith("--") else flag):
                return flag
    return None


def refused_launch_argument(family: str, launch_args: Sequence[str]) -> str | None:
    """The first of *launch_args* that takes a native session off its enforced connection.

    :param launch_args: What a person or agent supplied, without Omnigent's own arguments.
    :returns: The argument as the message names it, e.g. ``"--oss"``, or ``None``.
    """
    if family == "copilot":
        return refused_copilot_option(launch_args)
    if family == "claude":
        from omnigent.harnesses.claude_native.caller_settings import _CLAUDE_REQUIRED_VALUE_FLAGS

        # Claude Code reads a ``--`` after such an option as its value, not as the end of options.
        launch_args = [
            arg
            for before, arg in zip(("", *launch_args), launch_args, strict=False)
            if arg != "--" or before not in _CLAUDE_REQUIRED_VALUE_FLAGS
        ]
    flag = _found_flag(launch_args, _REFUSED_FLAGS[family])
    if flag is None and family == "codex":
        from omnigent.harnesses.codex_native.launch_args import codex_config_overrides

        for override in codex_config_overrides(launch_args):
            key = override.partition("=")[0].strip()
            # Older Codex versions take the provider from the profile this key names.
            if key in ("model_provider", "profile"):
                return f"-c {key}"
    return flag


def without_enforced_connection(family: str) -> ProjectConnectionError:
    """The refusal of a session without the *family* connection its project enforces."""
    return ProjectConnectionError(
        f"The project enforces its {family} connection, and this session was not set up to "
        "use it, so it would run on the host's own login. Start a new session in the "
        "project instead. The session was not started."
    )


def takes_no_connection(harness: str | None) -> bool:
    """Whether *harness* is an ACP agent that no project connection can serve.

    It could run any model on the host's own login, so an enforcing project refuses it.
    """
    return (harness or "").split(":")[0] == "acp" and harness_family(harness) is None


def unusable_agent(enforced: Sequence[str]) -> str:
    """Why an agent that takes no connection cannot be used where *enforced* ones are."""
    names = ", ".join(family.capitalize() for family in enforced)
    return (
        f"This agent cannot be used in this project. The project enforces its {names} "
        "connection, which this agent cannot use, so it would run on the computer's own login. "
        f"{USE_AGENT_ELSEWHERE}"
    )


def refuse_launch_arguments(family: str, launch_args: Sequence[str]) -> None:
    """Refuse *launch_args* that leave the project's enforced *family* connection.

    :raises ProjectConnectionError: Naming the argument.
    """
    argument = refused_launch_argument(family, launch_args)
    if argument is None:
        return
    if family == "copilot":
        reason = (
            f"The Copilot option {argument} is not allowed in this session: its project "
            "enforces a connection, and Omnigent does not know this option as one that "
            "keeps the session on it."
        )
    else:
        reason = (
            f"The session's launch arguments select their own {argument}, which "
            f"conflicts with the project's enforced {family} connection."
        )
    raise ProjectConnectionError(f"{reason} Start a new session without it.")


def require_applicable_connection(
    *,
    project_config: Mapping[str, Any] | None,
    harness: str | None,
    executor_auth: object | None,
    launch_args: Sequence[str] | None,
) -> None:
    """Refuse a session that cannot run under a connection its project enforces.

    The agent's explicit ``executor.auth`` wins over the connection.
    A harness with no connection of its own family is left alone. Under
    ``enforce`` the session refuses to start when the connection cannot route it,
    or when the caller's launch args select a profile, provider, settings file, login or
    remote session.

    :param project_config: The project's ``config`` object.
    :param harness: The session's harness, e.g. ``"codex-native"``.
    :param executor_auth: The agent's ``executor.auth``, or ``None``.
    :param launch_args: The session's launch args.
    :raises ProjectConnectionError: When enforce cannot be satisfied.
    """
    harness = _resolved_harness(harness)
    family = harness_family(harness)
    connections = connections_from_config(project_config)
    connection = connections.get(family) if family else None
    if executor_auth is not None:
        return
    if connection is None:
        _refuse_unroutable_harness(harness, connections)
        return
    if not connection.enforce:
        return
    if not connection.managed:
        raise ProjectConnectionError(
            f"{_host_configuration_unused(connection.family)}, and the project enforces it, so "
            f"the session cannot start. Bind a managed {connection.family} connection in the "
            "project's settings, or remove the stored one."
        )
    if harness in _NATIVE_HARNESSES:
        refuse_launch_arguments(connection.family, launch_args or [])


def _refuse_unroutable_harness(
    harness: str | None, connections: Mapping[str, ProjectConnection]
) -> None:
    """Refuse a harness whose family is unknown while the project enforces a connection.

    An ``auto`` harness may become any family, and an ACP agent that takes no managed
    connection runs on the host's own login, so neither can be shown to avoid it.

    :param harness: The resolved harness, e.g. ``"auto"`` or ``"acp:claude-code"``.
    :param connections: The project's connections by family.
    :raises ProjectConnectionError: When the harness cannot be placed under an enforced connection.
    """
    enforced = [family for family, found in connections.items() if found.enforce]
    if harness == "auto" and enforced:
        raise ProjectConnectionError(
            f"The project enforces its {', '.join(enforced)} connection, so the session "
            "needs a specific harness: automatic or unknown harness selection could run "
            "on the host's own login."
        )
    if enforced and takes_no_connection(harness):
        raise ProjectConnectionError(unusable_agent(enforced))


_MAX_PARENTS = 16


def connection_owner(conversation_store: Any, conversation: Any) -> str | None:
    """The owner whose connections *conversation* may use, or ``None``.

    A sub-agent starts before its own owner is stored. Until then its parent's counts,
    when both run on one runner: that runner can already ask for the parent's key.
    """
    owner: str | None = conversation_store.get_session_owner(conversation.id, owner_only=True)
    if owner is not None or not conversation.runner_id or not conversation.parent_conversation_id:
        return owner
    parent = conversation_store.get_conversation(conversation.parent_conversation_id)
    if parent is None or parent.runner_id != conversation.runner_id:
        return None
    return conversation_store.get_session_owner(parent.id, owner_only=True)


def project_lineage(conversation_store: Any, conversation: Any) -> list[Any]:
    """*conversation* and the parents read to find its project, which the last one holds.

    A child session is filed in no project and belongs to its parent's. A parent
    is followed only while it has the child's owner, so the child gets nothing
    its parent lacks.
    """

    def owner(session: Any) -> str | None:
        return connection_owner(conversation_store, session)

    lineage = [conversation]
    while lineage[-1].project_id is None and len(lineage) <= _MAX_PARENTS:
        parent_id = lineage[-1].parent_conversation_id
        parent = conversation_store.get_conversation(parent_id) if parent_id else None
        if parent is None or owner(parent) != owner(conversation):
            break
        lineage.append(parent)
    return lineage


def session_project_id(conversation_store: Any, conversation: Any) -> str | None:
    """The project *conversation* belongs to: its own, else its parent's, else ``None``."""
    return project_lineage(conversation_store, conversation)[-1].project_id


def inherited_project_id(conversation_store: Any, parent_session_id: str | None) -> str | None:
    """The project a new child of *parent_session_id* belongs to; ``None`` without one."""
    if conversation_store is None or parent_session_id is None:
        return None
    parent = conversation_store.get_conversation(parent_session_id)
    return session_project_id(conversation_store, parent) if parent is not None else None


def connection_for_new_session(
    *,
    enabled: bool,
    required: bool,
    project_store: ProjectStore | None,
    project_id: str | None,
    parent_project_id: str | None,
    is_child: bool,
    user_id: str | None,
    harness: str | None,
    executor_auth: object | None,
    launch_args: list[str] | None,
) -> dict[str, str]:
    """The labels that put a new session on its project's connection, on any creation path.

    A child session without its own project uses its parent's. The agent's own
    ``executor.auth`` wins, then the project's connection; enforce refuses a
    harness that cannot apply it. A session whose project still names the host's own
    harness configuration gets a note instead of a route. While the feature is off there
    are no labels. Blocking (reads the project store).

    :param enabled: Whether the ``project_connections`` feature is on.
    :param required: Whether the server requires a project for top-level sessions.
    :param project_id: The project the session is filed in, or ``None``.
    :param parent_project_id: The parent session's project, for a child session.
    :param is_child: A sub-agent or worker session.
    :param user_id: The project's owner, e.g. the creating user.
    :param harness: The session's harness, e.g. ``"codex-native"``.
    :param executor_auth: The agent's ``executor.auth``, or ``None``.
    :param launch_args: The session's launch args.
    :returns: The connection labels to stamp on the session.
    :raises ProjectConnectionError: When a project is required and none was named, or
        enforce cannot be satisfied.
    """
    labels: dict[str, str] = {}
    if not enabled:
        return labels
    require_project_if_configured(project_id, is_child=is_child, required=required)
    if project_id is None and is_child:
        project_id = parent_project_id
    if project_id is None or project_store is None:
        return labels
    project = project_store.get(project_id, user_id=user_id)
    if project is None or not project.config.get(CONNECTIONS_KEY):
        return labels
    if _resolved_harness(harness) == "copilot-native":
        executor_auth = None  # its launch never applies the agent's own credential
    require_applicable_connection(
        project_config=project.config,
        harness=harness,
        executor_auth=executor_auth,
        launch_args=launch_args,
    )
    # A routed session's harness drops ambient model credentials at launch.
    routed = routed_family(
        project_config=project.config,
        harness=harness,
        executor_auth=executor_auth,
    )
    if routed is not None:
        labels[PROJECT_CONNECTION_LABEL_KEY] = routing_label(routed)
        managed_id = managed_connection_id(project.config, routed)
        if managed_id is not None:
            labels[MANAGED_CONNECTION_LABEL_KEY] = managed_id
        return labels
    family = harness_family(harness) if executor_auth is None else None
    if family is not None and family in connections_from_config(project.config):
        labels[PROJECT_CONNECTION_NOTE_LABEL_KEY] = (
            f"{_host_configuration_unused(family)}, so this session runs on the host's own "
            f"login. To use a connection, bind a managed {family} connection in the project's "
            "settings and start a new session."
        )
    return labels


async def load_agent_spec(
    agent: Agent, agent_cache: AgentCache | None, logger: logging.Logger
) -> AgentSpec | None:
    """The agent's own spec, or ``None`` when it has none that can be read.

    An unreadable spec cannot declare ``executor.auth``, so the connection applies.
    """
    if agent_cache is None or not agent.bundle_location:
        return None
    try:
        loaded = await asyncio.to_thread(
            agent_cache.load,
            agent.id,
            agent.bundle_location,
            expand_env=agent.operator_authored,
        )
    except (OSError, ValueError, RuntimeError, KeyError, AttributeError, ImportError):
        logger.warning("create: spec load for project connection failed", exc_info=True)
        return None
    return loaded.spec


async def apply_project_connection_at_create(
    *,
    request: Request,
    project_id: str | None,
    project_store: ProjectStore | None,
    user_id: str | None,
    parent_session_id: str | None,
    sub_spec: AgentSpec | None,
    own_spec: AgentSpec | None,
    agent: Agent,
    agent_cache: AgentCache | None,
    selected_harness: str | None,
    validated_launch_args: list[str] | None,
    logger: logging.Logger,
) -> dict[str, str]:
    """Apply the project's connection to a new session created through the JSON route.

    See :func:`connection_for_new_session`; this resolves the agent's spec first.

    :param parent_session_id: The parent session of a sub-agent, which inherits its project.
    :param sub_spec: The sub-agent's spec, or ``None``.
    :param own_spec: The agent's own spec, or ``None``.
    :param selected_harness: The session's harness, e.g. ``"codex-native"``.
    :param validated_launch_args: The session's launch args.
    :returns: The connection labels to stamp on the session.
    :raises ProjectConnectionError: When the project is required and none was named, or enforce
        cannot be satisfied.
    """
    if not connections_enabled(request):
        return {}
    spec = sub_spec if sub_spec is not None else own_spec
    if spec is None:
        spec = await load_agent_spec(agent, agent_cache, logger)
    sessions = getattr(request.app.state, "conversation_store", None)
    return await asyncio.to_thread(
        lambda: connection_for_new_session(
            enabled=True,
            required=project_required(request),
            project_store=project_store,
            project_id=project_id,
            parent_project_id=inherited_project_id(sessions, parent_session_id),
            is_child=parent_session_id is not None,
            user_id=user_id,
            harness=namespaced_harness(selected_harness, spec.executor if spec else None),
            executor_auth=spec.executor.auth if spec else None,
            launch_args=validated_launch_args,
        )
    )
