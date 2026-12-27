"""A project's managed connection for the Claude SDK and Codex SDK harnesses (fork feature).

The runner hands the harness process one environment variable, :data:`HANDOFF_ENV`,
holding the finished environment the connection needs (built by
``omnigent.runner.managed_connection_delivery``, the same builders the native
launches use). The harness reads and removes it before it builds its executor,
removes every ambient credential and endpoint of the family, and applies the
connection's values in their place. The key travels only in the environment, never
in an argument or a log.

Claude Code reads the values from the process environment (the CLI is the SDK's child);
its endpoint is also pinned in the invocation's ``--settings``, which a user settings
file cannot override. Codex gets its key in the executor's child environment and a
generated provider block in its ``-c`` overrides.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import os
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from omnigent.gateway_models import match_offered_model, offered_claude_name
from omnigent.inner.executor import ExecutorConfig
from omnigent.inner.secret_env import remove_env_names, set_env_values
from omnigent.project_connections import ambient_credentials_to_strip

HANDOFF_ENV = "OMNIGENT_SDK_CONNECTION"
_MODEL_ENV = {"claude": "HARNESS_CLAUDE_SDK_MODEL", "codex": "HARNESS_CODEX_MODEL"}


class SdkConnectionError(RuntimeError):
    """The runner marked the session as routed but the handoff cannot be read."""


@dataclass(frozen=True)
class SdkConnectionHandoff:
    """What the harness applies for a routed session. ``env`` holds the key.

    :param family: ``"claude"`` or ``"codex"``.
    :param env: Environment variables to set, e.g. ``{"ANTHROPIC_BASE_URL": "..."}``.
    :param settings_env: Claude's non-secret endpoint values to pin in ``--settings``.
    :param config_overrides: Codex ``-c`` overrides selecting the generated provider.
    :param models: The connection's entries for the family; a Codex entry's ``id`` is the
        name Codex sends.
    """

    family: str
    env: dict[str, str] = field(repr=False)
    settings_env: dict[str, str] = field(default_factory=dict, repr=False)
    config_overrides: tuple[str, ...] = ()
    models: tuple[dict[str, Any], ...] = ()

    def model_name(self, requested: str) -> str | None:
        """The connection's name for *requested*; ``None`` when it lists only others.

        A connection that lists no models, like one on the person's own login, takes any name.
        """
        if not self.models:
            return requested
        if self.family == "claude":
            return offered_claude_name(self.models, requested)
        entry = match_offered_model(self.models, requested)
        return str(entry["id"]) if entry else None


def handoff_env(
    family: str,
    env: Mapping[str, str],
    *,
    settings_env: Mapping[str, str] | None = None,
    config_overrides: tuple[str, ...] = (),
    models: Sequence[Mapping[str, Any]] = (),
) -> dict[str, str]:
    """The environment the runner gives an SDK harness for a managed connection.

    :param family: ``"claude"`` or ``"codex"``.
    :param env: The variables the harness sets, including the key.
    :param settings_env: Claude's non-secret endpoint values to pin in ``--settings``.
    :param config_overrides: Codex ``-c`` overrides.
    :param models: The connection's entries for the family, named as the harness sends them.
    """
    payload = {
        "family": family,
        "env": dict(env),
        "settings_env": dict(settings_env or {}),
        "config_overrides": list(config_overrides),
        "models": [dict(model) for model in models],
    }
    return {HANDOFF_ENV: json.dumps(payload)}


def take_handoff(environ: MutableMapping[str, str]) -> SdkConnectionHandoff | None:
    """Read the handoff and remove it from *environ*; ``None`` when the session is not routed.

    An empty model is removed too: the runner can only blank a variable the worker inherits,
    and the Codex executor would send the empty name.

    :param environ: The harness process environment (``os.environ``).
    :raises SdkConnectionError: When the handoff is present but unreadable, so the
        session refuses to start rather than run on the host's own login.
    """
    raw = environ.pop(HANDOFF_ENV, None)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        family, env = data["family"], data["env"]
        if family not in ("claude", "codex") or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in env.items()
        ):
            raise ValueError(family)
        if not environ.get(_MODEL_ENV[family]):
            environ.pop(_MODEL_ENV[family], None)
        return SdkConnectionHandoff(
            family,
            env,
            dict(data.get("settings_env") or {}),
            tuple(str(o) for o in data.get("config_overrides") or ()),
            tuple(dict(m) for m in data.get("models") or ()),
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SdkConnectionError(
            "The agent was not started: it did not get the settings of the project's connection. "
            "Start the session again."
        ) from None


def _apply(environ: MutableMapping[str, str], handoff: SdkConnectionHandoff) -> None:
    """Swap the family's ambient credentials and endpoints in *environ* for the connection's."""
    remove_env_names(environ, ambient_credentials_to_strip(handoff.family))
    set_env_values(environ, handoff.env)


#: Claude Code then ignores the credentials, key helper and addresses in every settings file.
#: It also ignores the person's own login, so a connection on that login cannot use it.
CLAUDE_PROVIDER_MANAGED_ENV = "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST"

CLAUDE_SUBAGENT_MODEL_ENV = "CLAUDE_CODE_SUBAGENT_MODEL"


def claude_kept_env(names: Iterable[str]) -> dict[str, str]:
    """Have Claude Code (from 2.1.333) take *names* from no settings file of a project.

    Unlike the switch above it keeps the person's login, and their settings still count.
    """
    return {"CLAUDE_CODE_HOST_KEEPS_ROUTE": "1", "CLAUDE_CODE_HOST_KEPT_ENV": ",".join(names)}


# Claude settings env of the routed session; empty when the session is not routed.
_pinned_settings_env: dict[str, str] = {}


def wrap_build_claude_sdk_executor(original: Callable[[], Any]) -> Callable[[], Any]:
    """Point a routed Claude SDK session at its connection and the connection's model name.

    The values go into the process environment before the executor builds (not its own env) so a
    sandboxed CLI's environment allowlist, which is built from it, keeps them.
    """
    taken: SdkConnectionHandoff | None = None

    @functools.wraps(original)
    def build() -> Any:
        nonlocal taken
        handoff = taken = take_handoff(os.environ) or taken
        if handoff is not None:
            _apply(os.environ, handoff)
            _pinned_settings_env.clear()
            _pinned_settings_env.update(handoff.settings_env)
        executor = original()
        if handoff is not None:
            executor.run_turn = _on_connection_model(executor.run_turn, handoff)
        return executor

    return build


def wrap_claude_settings_payload(original: Callable[..., str | None]) -> Callable[..., str | None]:
    """Pin a routed session's endpoint in the invocation's settings, over any settings file."""

    @functools.wraps(original)
    def payload(*args: Any, **kwargs: Any) -> str | None:
        result = original(*args, **kwargs)
        if not _pinned_settings_env:
            return result
        settings = json.loads(result) if result else {}
        settings["env"] = {**(settings.get("env") or {}), **_pinned_settings_env}
        # A helper in the person's or the project's settings outranks their own login.
        settings["apiKeyHelper"] = ""
        return json.dumps(settings, separators=(",", ":"))

    return payload


def wrap_claude_user_settings(original: Callable[..., Any]) -> Callable[..., Any]:
    """Keep the credentials and addresses of the host's Claude settings out of a routed worker.

    The executor copies the settings' ``env`` over the process environment, which holds the
    connection's key, for a worker that reads no settings file itself or runs in a sandbox.
    """

    @functools.wraps(original)
    def read(*args: Any, **kwargs: Any) -> Any:
        env, sources, has_api_key_helper = original(*args, **kwargs)
        if not _pinned_settings_env:
            return env, sources, has_api_key_helper
        dropped = {
            *ambient_credentials_to_strip("claude"),
            *_pinned_settings_env,
            CLAUDE_PROVIDER_MANAGED_ENV,
        }
        if "ANTHROPIC_AUTH_TOKEN" in _pinned_settings_env:
            dropped.discard("CLAUDE_CODE_OAUTH_TOKEN")  # the own login that the connection uses
        else:
            dropped.add(CLAUDE_SUBAGENT_MODEL_ENV)  # the handoff has it when it is offered
        # Windows takes a name in any letter case.
        kept = {name: value for name, value in env.items() if name.upper() not in dropped}
        return kept, sources, False

    return read


def _on_connection_model(
    run_turn: Callable[..., AsyncIterator[Any]], handoff: SdkConnectionHandoff
) -> Callable[..., Any]:
    """Run every turn on the connection's name for its model.

    A turn repeats the session's pick as it was typed, or names a model of its own, like a
    background title. A model missing from the connection's list runs on the worker's model.
    """

    @functools.wraps(run_turn)
    def run(
        messages: Any, tools: Any, system_prompt: str, config: ExecutorConfig | None = None
    ) -> AsyncIterator[Any]:
        if config is not None and config.model:
            config = dataclasses.replace(config, model=handoff.model_name(config.model))
        return run_turn(messages, tools, system_prompt, config)

    return run


def wrap_build_codex_executor(original: Callable[[], Any]) -> Callable[[], Any]:
    """Give a routed Codex SDK session its connection's key, provider and model name."""
    taken: SdkConnectionHandoff | None = None

    @functools.wraps(original)
    def build() -> Any:
        nonlocal taken
        # A failed turn builds a new executor in the same worker, after the handoff was removed.
        handoff = taken = take_handoff(os.environ) or taken
        executor = original()
        if handoff is not None:
            _apply(executor._env, handoff)
            executor._codex_config_overrides.extend(handoff.config_overrides)
            executor.run_turn = _on_connection_model(executor.run_turn, handoff)
        return executor

    return build
