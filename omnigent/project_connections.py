"""Project connections: a project names the harness's own model access for its sessions.

A connection is stored in the project's config under ``connections``, one per
harness family (``claude``, ``codex`` or ``copilot``). The harness-native source
names a Codex ``--profile`` from the host's ``config.toml`` or a Claude Code
``--settings`` file on the host; Omnigent stores the reference, never a key.
The managed source names a server-managed connection, whose key reaches the
harness through the credential broker. Copilot has only the managed source:
the Copilot SDK and the Copilot CLI agent (``acp:copilot-cli``) take it as a
BYOK provider, and a session without one uses the user's GitHub Copilot sign-in.

Precedence at session start, highest first: the agent's explicit
``executor.auth``, the project's connection, the host default. On an SDK
harness, other model access the agent names or an inference binding wins over a
managed connection that is not enforced and conflicts with an enforced one. Under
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

from omnigent.errors import HarnessConfigurationError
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
#: Families with no harness configuration a project could name: managed connections only.
MANAGED_ONLY_FAMILIES: frozenset[str] = frozenset({"copilot"})

# Harnesses whose native CLI takes the connection's launch flag.
_NATIVE_HARNESSES: dict[str, HarnessFamily] = {"claude-native": "claude", "codex-native": "codex"}
# The Claude and Codex SDK harnesses take a managed connection through their
# environment (``omnigent.inner.sdk_connection_handoff``) but have no launch flag
# for a profile or settings file, so enforce refuses a harness-native connection.
_SDK_HARNESSES: dict[str, HarnessFamily] = {"claude-sdk": "claude", "codex": "codex"}
# Harnesses that take a managed connection as a BYOK provider: the Copilot SDK
# through its session ``provider``, the Copilot CLI agent through its
# ``COPILOT_PROVIDER_*`` environment (see ``omnigent.inner.copilot_provider``).
_PROVIDER_HARNESSES: dict[str, HarnessFamily] = {
    "copilot": "copilot",
    "acp:copilot-cli": "copilot",
}
# Harnesses the runner hands a managed connection to without a launch flag.
_ENV_HARNESSES: dict[str, HarnessFamily] = {**_SDK_HARNESSES, **_PROVIDER_HARNESSES}

_CONNECTION_FIELDS = {
    "source",
    "codex_profile",
    "claude_settings",
    "enforce",
    "models",
    "isolate_config",
    "connection_id",
}
_MAX_MODELS = 64
_MAX_MODEL_ID = 200
_CONNECTION_ID = re.compile(r"^[0-9a-f]{32}$")
_PROFILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MAX_SETTINGS_PATH = 1024
_WINDOWS_DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")
_POSIX_DEVICE_ROOTS = ("/dev", "/proc", "/sys")
_WINDOWS_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{prefix}{digit}" for prefix in ("COM", "LPT") for digit in "123456789"}
)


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

    :param family: ``"claude"`` or ``"codex"``.
    :param codex_profile: Codex profile name from the host's ``config.toml``.
    :param claude_settings: Path of a Claude Code settings file on the host.
    :param enforce: Refuse to start rather than fall back to another credential.
    :param models: Model ids the project offers, default first; empty to take
        them from the profile or settings file.
    :param isolate_config: Give each routed session its own harness config
        directory, without the user's credential files.
    :param connection_id: Id of a server-managed connection; its key reaches the
        harness through the credential broker, never through the project.
    """

    family: HarnessFamily
    codex_profile: str | None = None
    claude_settings: str | None = None
    enforce: bool = True
    models: tuple[str, ...] = ()
    isolate_config: bool = True
    connection_id: str | None = None

    @property
    def managed(self) -> bool:
        """Whether this binds a server-managed connection."""
        return self.connection_id is not None

    def as_config(self) -> dict[str, Any]:
        """The stored form, as kept under the project's ``connections``."""
        stored: dict[str, Any] = {
            "source": SOURCE_MANAGED if self.managed else SOURCE_HARNESS_NATIVE,
            "enforce": self.enforce,
            "isolate_config": self.isolate_config,
        }
        if self.connection_id is not None:
            stored["connection_id"] = self.connection_id
        if self.codex_profile is not None:
            stored["codex_profile"] = self.codex_profile
        if self.claude_settings is not None:
            stored["claude_settings"] = self.claude_settings
        if self.models:
            stored["models"] = list(self.models)
        return stored

    def launch_args(self) -> list[str]:
        """The harness CLI flag that selects this connection; none for a managed one."""
        if self.managed:
            return []
        if self.family == "codex":
            return ["--profile", str(self.codex_profile)]
        return ["--settings", str(self.claude_settings)]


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
    harness = _resolved_harness(harness)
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
    ``acp:copilot-cli``; the canonical harness is just ``acp``.

    :param harness: The session's harness, canonical or not.
    :param executor: The agent spec's executor, or ``None``.
    """
    if harness != "acp":
        return harness
    config = getattr(executor, "config", None)
    declared = config.get("harness") if isinstance(config, dict) else None
    return declared if isinstance(declared, str) and declared.startswith("acp:") else harness


def is_plain_host_path(value: str) -> bool:
    r"""Whether *value* is a plain file path a host may open for a connection.

    Accepts an absolute POSIX path, a Windows drive path or a ``~`` path. Refuses
    relative paths, UNC shares and device namespaces (``\\server\share``,
    ``\\.\pipe``, ``//server``), POSIX device trees (``/dev``, ``/proc``,
    ``/sys``) and Windows device names (``C:\x\NUL``): opening one can hang the
    reader or make a Windows host authenticate to another machine.

    :param value: The path, e.g. ``"~/.claude/team.json"`` or ``"C:\cfg\team.json"``.
    """
    if value.startswith(("\\\\", "//", "\\/", "/\\")):
        return False
    if value == "~" or value.startswith(("~/", "~\\")):
        rest = value[1:]
    elif _WINDOWS_DRIVE_PATH.match(value):
        rest = value[2:]
    elif value.startswith("/"):
        rest = value
        if any(rest == root or rest.startswith(f"{root}/") for root in _POSIX_DEVICE_ROOTS):
            return False
    else:
        return False
    for part in re.split(r"[\\/]", rest):
        if part.split(".", 1)[0].rstrip(" ").upper() in _WINDOWS_DEVICE_NAMES:
            return False
    return bool(rest.strip("\\/ "))


def _parse_models(raw: object) -> tuple[str, ...]:
    if raw is None:
        return ()
    if (
        not isinstance(raw, list)
        or len(raw) > _MAX_MODELS
        or not all(
            isinstance(model, str)
            and model.strip()
            and len(model) <= _MAX_MODEL_ID
            and all(ord(char) >= 32 for char in model)
            for model in raw
        )
    ):
        raise ProjectConnectionError("models must be a list of model ids, the default first")
    return tuple(dict.fromkeys(model.strip() for model in raw))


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
        ``{"source": "harness-native", "codex_profile": "team-a"}``.
    :raises ProjectConnectionError: On an unknown family or field, a source
        other than ``harness-native``, a missing or malformed reference, or a
        reference for the other family.
    """
    if not _is_family(family):
        raise _unknown_family(family)
    if not isinstance(raw, Mapping):
        raise ProjectConnectionError(f"The {family} connection must be an object")
    unknown = set(raw) - _CONNECTION_FIELDS
    if unknown:
        raise ProjectConnectionError(
            f"Unknown {family} connection field {sorted(unknown)[0]!r}. Omnigent stores "
            "references to the harness's own configuration, never keys."
        )
    source = raw.get("source", SOURCE_HARNESS_NATIVE)
    if family in MANAGED_ONLY_FAMILIES and source != SOURCE_MANAGED:
        raise ProjectConnectionError(
            f"A {family} connection must be a managed connection: Copilot has no "
            "configuration file a project could name, and without a connection its "
            "sessions use the user's GitHub Copilot sign-in."
        )
    if source == SOURCE_MANAGED:
        connection_id = raw.get("connection_id")
        enforce = raw.get("enforce", True)
        if not isinstance(connection_id, str) or not _CONNECTION_ID.match(connection_id):
            raise ProjectConnectionError("connection_id must be the id of a managed connection")
        if raw.get("codex_profile") is not None or raw.get("claude_settings") is not None:
            raise ProjectConnectionError(
                f"A managed {family} connection cannot also name a profile or settings file"
            )
        if not isinstance(enforce, bool):
            raise ProjectConnectionError("enforce must be true or false")
        return ProjectConnection(family, enforce=enforce, connection_id=connection_id)
    if source != SOURCE_HARNESS_NATIVE or raw.get("connection_id") is not None:
        raise ProjectConnectionError(
            f"Unsupported {family} connection source {source!r}; use harness-native or managed"
        )
    profile = raw.get("codex_profile")
    settings = raw.get("claude_settings")
    other = settings if family == "codex" else profile
    if other is not None:
        wrong = "claude_settings" if family == "codex" else "codex_profile"
        raise ProjectConnectionError(f"The {family} connection cannot set {wrong}")
    enforce = raw.get("enforce", True)
    if not isinstance(enforce, bool):
        raise ProjectConnectionError("enforce must be true or false")
    isolate = raw.get("isolate_config", True)
    if not isinstance(isolate, bool):
        raise ProjectConnectionError("isolate_config must be true or false")
    models = _parse_models(raw.get("models"))
    if family == "codex":
        if not isinstance(profile, str) or not _PROFILE_NAME.match(profile):
            raise ProjectConnectionError(
                "codex_profile must name a profile from the host's Codex config.toml "
                "(letters, digits, '.', '_' and '-')"
            )
        return ProjectConnection(
            "codex", codex_profile=profile, enforce=enforce, models=models, isolate_config=isolate
        )
    if (
        not isinstance(settings, str)
        or len(settings) > _MAX_SETTINGS_PATH
        or any(ord(char) < 32 for char in settings)
        # An inline JSON document would put credentials into the project config.
        or not is_plain_host_path(settings.strip())
    ):
        raise ProjectConnectionError(
            "claude_settings must be the absolute path of a Claude Code settings file on "
            "the host (or start with ~), not a network share or device"
        )
    return ProjectConnection(
        "claude",
        claude_settings=settings.strip(),
        enforce=enforce,
        models=models,
        isolate_config=isolate,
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
    :param family: ``"claude"`` or ``"codex"``.
    :param raw: The connection mapping to store.
    """
    connection = parse_connection(family, raw)
    updated = dict(config or {})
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


def split_settings_args(args: Sequence[str]) -> tuple[list[str], list[str]]:
    """Separate the ``--settings`` values from the other Claude args.

    Claude Code keeps only the last ``--settings``, so the caller merges these
    values into the settings Omnigent generates instead of passing both.

    :param args: Claude CLI args, e.g. ``["--model", "opus", "--settings", "/p/s.json"]``.
    :returns: ``(remaining_args, settings_values)``, values in the order given.
    """
    remaining: list[str] = []
    values: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            remaining.extend(args[index:])
            break
        if arg == "--settings" and index + 1 < len(args):
            values.append(args[index + 1])
            index += 2
            continue
        if arg.startswith("--settings="):
            values.append(arg.partition("=")[2])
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


def _has_flag(args: Sequence[str], flags: Sequence[str]) -> bool:
    for arg in args:
        if arg == "--":
            break
        if arg in flags or any(
            arg.startswith(f"{flag}=") for flag in flags if flag.startswith("--")
        ):
            return True
    return False


#: Session label naming the harness family whose project connection routes the session.
PROJECT_CONNECTION_LABEL_KEY = "omnigent.project_connection"

#: Claude Code endpoint and provider switches: any of them sends a session's
#: requests, and its connection's key, somewhere other than the connection says.
CLAUDE_ENDPOINT_ENV = (
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_CUSTOM_HEADERS",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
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
}


def routed_family(
    *,
    project_config: Mapping[str, Any] | None,
    harness: str | None,
    executor_auth: object | None,
    launch_args: Sequence[str] | None,
) -> HarnessFamily | None:
    """The family of the connection that routes this native session, or ``None``.

    Call with the launch args returned by :func:`apply_connection_to_launch_args`:
    a session is routed when its native harness has a connection and the
    connection's selector reached the launch args.

    :param project_config: The project's ``config`` object.
    :param harness: The session's harness, e.g. ``"claude-native"``.
    :param executor_auth: The agent's ``executor.auth``, or ``None``.
    :param launch_args: The session's final launch args.
    """
    harness = _resolved_harness(harness)
    family = _NATIVE_HARNESSES.get(harness or "") or _ENV_HARNESSES.get(harness or "")
    if family is None or executor_auth is not None:
        return None
    connection = connections_from_config(project_config).get(family)
    if connection is None:
        return None
    if connection.managed:
        # Delivered through the environment; no launch flag to look for.
        return family
    if family in MANAGED_ONLY_FAMILIES or harness in _SDK_HARNESSES:
        return None
    selector = "--profile" if family == "codex" else "--settings"
    flags = ("--profile", "-p") if family == "codex" else ("--settings",)
    chosen = connection.launch_args()[1]
    args = list(launch_args or [])
    for index, arg in enumerate(args):
        if arg == "--":
            break
        if arg in flags and index + 1 < len(args) and args[index + 1] == chosen:
            return family
        if arg == f"{selector}={chosen}":
            return family
    return None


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


def routing_label(family: HarnessFamily, *, isolate_config: bool) -> str:
    """The :data:`PROJECT_CONNECTION_LABEL_KEY` value of a routed session.

    :param family: The routing connection's family.
    :param isolate_config: Whether the session gets its own config directory.
    """
    return f"{family}{_ISOLATED_SUFFIX}" if isolate_config else family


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


def apply_connection_to_launch_args(
    *,
    project_config: Mapping[str, Any] | None,
    harness: str | None,
    executor_auth: object | None,
    launch_args: Sequence[str] | None,
) -> list[str] | None:
    """Resolve the project's connection into the session's native launch args.

    The agent's explicit ``executor.auth`` wins over the connection, and a
    harness with no connection of its own family is left alone. Under
    ``enforce`` the session refuses to start when the harness cannot apply the
    connection, or when the caller's launch args already select another
    profile or settings file.

    :param project_config: The project's ``config`` object.
    :param harness: The session's harness, e.g. ``"codex-native"``.
    :param executor_auth: The agent's ``executor.auth``, or ``None``.
    :param launch_args: The session's launch args so far.
    :returns: The launch args to persist (a new list when changed).
    :raises ProjectConnectionError: When enforce cannot be satisfied.
    """
    harness = _resolved_harness(harness)
    family = harness_family(harness)
    connections = connections_from_config(project_config)
    connection = connections.get(family) if family else None
    args = list(launch_args) if launch_args is not None else None
    if executor_auth is not None:
        return args
    if connection is None:
        _refuse_unroutable_harness(harness, connections)
        return args
    if harness in _ENV_HARNESSES and connection.managed:
        # The runner hands the harness the connection in its environment; no launch flag.
        return args
    if harness not in _NATIVE_HARNESSES:
        if connection.enforce:
            raise ProjectConnectionError(
                f"The project's {family} connection cannot be applied to the {harness} "
                "harness yet, and the project enforces it. Use the native harness or "
                "turn enforcement off for this connection."
            )
        return args
    selector = ("--profile", "-p") if family == "codex" else ("--settings",)
    current = args or []
    if _has_flag(current, selector):
        if connection.enforce:
            raise ProjectConnectionError(
                f"The session's launch arguments select their own {selector[0]}, which "
                f"conflicts with the project's enforced {family} connection."
            )
        return args
    return [*current, *connection.launch_args()] if not connection.managed else args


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
    if (
        enforced
        and harness is not None
        and harness.split(":")[0] == "acp"
        and not harness_family(harness)
    ):
        raise ProjectConnectionError(
            f"The project enforces its {', '.join(enforced)} connection, and this ACP agent "
            "is not one that takes a managed connection (use acp:copilot-cli for Copilot "
            "CLI), so it could run on the host's own login."
        )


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
) -> tuple[list[str] | None, dict[str, str]]:
    """Apply the project's connection to a new session, on any creation path.

    A child session without its own project uses its parent's. The agent's own
    ``executor.auth`` wins, then the project's connection; enforce refuses a
    harness that cannot apply it. While the feature is off the launch args come
    back unchanged with no labels. Blocking (reads the project store).

    :param enabled: Whether the ``project_connections`` feature is on.
    :param required: Whether the server requires a project for top-level sessions.
    :param project_id: The project the session is filed in, or ``None``.
    :param parent_project_id: The parent session's project, for a child session.
    :param is_child: A sub-agent or worker session.
    :param user_id: The project's owner, e.g. the creating user.
    :param harness: The session's harness, e.g. ``"codex-native"``.
    :param executor_auth: The agent's ``executor.auth``, or ``None``.
    :param launch_args: The session's launch args so far.
    :returns: The launch args to persist and the routing labels to stamp on the session.
    :raises ProjectConnectionError: When a project is required and none was named, or
        enforce cannot be satisfied.
    """
    labels: dict[str, str] = {}
    if not enabled:
        return launch_args, labels
    require_project_if_configured(project_id, is_child=is_child, required=required)
    if project_id is None and is_child:
        project_id = parent_project_id
    if project_id is None or project_store is None:
        return launch_args, labels
    project = project_store.get(project_id, user_id=user_id)
    if project is None or not project.config.get(CONNECTIONS_KEY):
        return launch_args, labels
    routed_args = apply_connection_to_launch_args(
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
        launch_args=routed_args,
    )
    if routed is not None:
        labels[PROJECT_CONNECTION_LABEL_KEY] = routing_label(
            routed, isolate_config=connections_from_config(project.config)[routed].isolate_config
        )
        managed_id = managed_connection_id(project.config, routed)
        if managed_id is not None:
            labels[MANAGED_CONNECTION_LABEL_KEY] = managed_id
    return routed_args, labels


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
) -> tuple[list[str] | None, dict[str, str]]:
    """Apply the project's connection to a new session created through the JSON route.

    See :func:`connection_for_new_session`; this resolves the agent's spec first.

    :param parent_session_id: The parent session of a sub-agent, which inherits its project.
    :param sub_spec: The sub-agent's spec, or ``None``.
    :param own_spec: The agent's own spec, or ``None``.
    :param selected_harness: The session's harness, e.g. ``"codex-native"``.
    :param validated_launch_args: The launch args so far.
    :returns: The launch args to persist and the routing labels to stamp on the session.
    :raises ProjectConnectionError: When the project is required and none was named, or enforce
        cannot be satisfied.
    """
    if not connections_enabled(request):
        return validated_launch_args, {}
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
