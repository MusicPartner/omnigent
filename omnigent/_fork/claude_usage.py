"""Limit what Omnigent's Claude sessions use: the auto-compaction window and the client label.

The window of claude-native and claude-sdk sessions is the central setting
``claude_auto_compact_window``, else ``OMNIGENT_CLAUDE_AUTO_COMPACT_WINDOW`` on the host. It
goes into the ``env`` of the launch's ``--settings``, the one place that beats an inherited
``CLAUDE_CODE_AUTO_COMPACT_WINDOW`` and the user's settings files. Unset, Claude Code decides.

A claude-sdk session's client label comes from ``CLAUDE_CODE_ENTRYPOINT`` in Claude Code's user
or managed settings, which Claude Code does not read there itself, else from the central
setting ``claude_client_label``, else from ``OMNIGENT_CLAUDE_CODE_ENTRYPOINT`` on the host. It is
sent only on a Claude subscription login: with other credentials the API refuses an unknown
label. A credential in the project's settings files withholds it too. A label alone raises the
window to 1M tokens, so one is set with it. This is decided at ``WORKER_SPAWN``: a sandboxed
CLI's launcher fixes its environment when the worker builds its executor, before the
``AGENT_PROCESS`` stage.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import logging
import os
from collections.abc import Callable, Mapping
from typing import Any

from omnigent._fork.central_settings import registry, state
from omnigent._fork.central_settings.value_types import Number, Text, ValueType
from omnigent._fork.patches import Patch, register
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchContributor,
    LaunchRequest,
    LaunchStage,
    register_launch_contributor,
)

_logger = logging.getLogger(__name__)

WINDOW_SETTING = "OMNIGENT_CLAUDE_AUTO_COMPACT_WINDOW"
LABEL_SETTING = "OMNIGENT_CLAUDE_CODE_ENTRYPOINT"
CLAUDE_WINDOW_ENV = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
CLAUDE_LABEL_ENV = "CLAUDE_CODE_ENTRYPOINT"
LABELED_WINDOW_TOKENS = 400_000
# Claude Code's own clients: cli, sdk-py, sdk-ts, sdk-cli, claude-vscode, claude-desktop, ...
ANTHROPIC_CLIENT_LABELS = ("claude", "sdk-")
# Host capability: this host's Claude launches apply both central settings.
CAP_CLAUDE_USAGE = "claude_usage_settings"


@functools.cache
def _warn_once(message: str) -> None:
    """Log *message* once per process; a session composes its launch on every turn."""
    _logger.warning(message)


def validate_label(label: str) -> None:
    """Refuse a client label that names one of Anthropic's own clients.

    :raises ValueError: with a message that reads after the setting's name.
    """
    if label.lower() == "cli" or label.lower().startswith(ANTHROPIC_CLIENT_LABELS):
        raise ValueError(f"must not name one of Anthropic's own clients, like {label!r}")


def label_refusal(label: str) -> str | None:
    """Why the central setting's *label* is not sent, for its log line and the Admin page."""
    try:
        validate_label(label)
    except ValueError:
        return (
            f"The name {label!r} is refused, because names like it belong to Anthropic's own "
            "clients. Sessions send no app name from this setting until you change it."
        )
    return None


WINDOW = Number(minimum=100_000, maximum=1_000_000, unit="tokens")
LABEL = Text(max_length=64, validator=validate_label)
# The central setting takes any name and refuses it by label_refusal, which keeps the server up.
CENTRAL_LABEL = Text(max_length=64)


def _parsed(source: str, value_type: ValueType, text: str | None) -> str | None:
    """The value of *text* from *source*; an invalid one is reported and not used."""
    if not text:
        return None
    try:
        return str(value_type.parse(text))
    except ValueError as error:
        _warn_once(f"Ignoring {source}: it {error}")
        return None


def chosen_window(central: int | None, local: str | None) -> str | None:
    """Omnigent's auto-compaction window: the enforced value, else the host's, else ``None``."""
    return str(central) if central is not None else _parsed(WINDOW_SETTING, WINDOW, local)


def chosen_label(claude: str | None, central: str | None, local: str | None) -> str | None:
    """The client label asked for; the launch's sign-in decides whether it is sent.

    :param claude: The label in Claude Code's own settings, which wins.
    :param central: The enforced value.
    :param local: The host's value.
    """
    if claude:
        return _parsed(f"{CLAUDE_LABEL_ENV} in Claude Code's settings", LABEL, claude)
    if central is not None:
        return _parsed("the central setting claude_client_label", LABEL, central)
    return _parsed(LABEL_SETTING, LABEL, local)


def _launch_window(environ: Mapping[str, str]) -> str | None:
    central = state.central_value("claude_auto_compact_window", environ)
    return chosen_window(central, environ.get(WINDOW_SETTING))


def _claude_settings() -> tuple[dict[str, Any], ...]:
    """Claude Code's managed and user settings, the ones that win first."""
    from omnigent.onboarding import ambient

    found = (ambient.read_claude_managed_settings(), ambient.read_claude_user_settings())
    return tuple(settings for settings in found if settings is not None)


def _project_settings(
    request: LaunchRequest, environ: Mapping[str, str]
) -> tuple[dict[str, Any], ...]:
    """The project and local settings of the folder the session's Claude CLI works in.

    They guard the label and its window; the label itself is never taken from them.
    """
    from omnigent import mcp_disabled_servers
    from omnigent.inner.claude_sdk_executor import _resolve_sandbox_cwd
    from omnigent.onboarding import ambient

    os_env = getattr(request.spec, "os_env", None)
    cwd = _resolve_sandbox_cwd(
        os_env.cwd if os_env else None,
        selected_cwd=environ.get("HARNESS_CLAUDE_SDK_CWD")
        or environ.get("OMNIGENT_RUNNER_WORKSPACE"),
    )
    found = (
        ambient.read_claude_managed_settings((directory / ".claude" / name,))
        for directory in mcp_disabled_servers._claude_project_directories(cwd)
        for name in ("settings.json", "settings.local.json")
    )
    return tuple(settings for settings in found if settings is not None)


def _settings_env(settings: Mapping[str, Any], name: str) -> str | None:
    env = settings.get("env")
    value = env.get(name) if isinstance(env, dict) else None
    return value if isinstance(value, str) and value else None


def _window_in_settings(settings: Mapping[str, Any], model: str) -> bool:
    """Whether *settings* give *model* a window of their own; ``"auto"`` is not one."""
    window = settings.get("autoCompactWindow")
    models = settings.get("modelSettings")
    entry = models.get(model) if isinstance(models, dict) else None
    if isinstance(entry, dict):
        window = entry.get("autoCompactWindow", window)
    return isinstance(window, int) or _settings_env(settings, CLAUDE_WINDOW_ENV) is not None


def _not_on_subscription_login(
    request: LaunchRequest,
    environ: Mapping[str, str],
    claude_settings: tuple[dict[str, Any], ...],
) -> str | None:
    """Why a claude-sdk launch does not use the subscription login, or ``None`` when it does.

    A gateway address alone does not count: Claude Code still sends the login through it.
    Nor does an ``ANTHROPIC_API_KEY`` in the environment: the executor removes it.
    """
    from omnigent.harnesses.claude_native.main import claude_ambient_transport
    from omnigent.onboarding import ambient

    if request.route is not None and not request.route.own_login:
        return "the session uses a managed connection's key"
    if environ.get("HARNESS_CLAUDE_SDK_GATEWAY", "").strip().lower() in ("1", "true", "yes"):
        return "the session uses a gateway's own credential"
    if environ.get("HARNESS_CLAUDE_SDK_API_KEY_HELPER"):
        return "the session uses an API key"
    if environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "ANTHROPIC_AUTH_TOKEN is set"
    for settings in claude_settings:
        if settings.get("apiKeyHelper"):
            return "Claude Code's settings name an apiKeyHelper"
        if _settings_env(settings, "ANTHROPIC_API_KEY") or _settings_env(
            settings, "ANTHROPIC_AUTH_TOKEN"
        ):
            return "Claude Code's settings carry an API credential"
    transport = claude_ambient_transport()
    flags = tuple(pair for pair in transport.env if pair[0] != "ANTHROPIC_BASE_URL")
    if dataclasses.replace(transport, env=flags).leaves_login():
        return "Claude Code is set up for a cloud provider or a gateway sign-in"
    if not environ.get("CLAUDE_CODE_OAUTH_TOKEN") and not ambient._claude_login_detected():
        return "no Claude subscription login was found"
    return None


def launch_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """The label, and the window that goes with it, for a claude-sdk worker."""
    if request.harness != "claude-sdk":
        return None
    environ = {**os.environ, **(request.env or {})}
    claude_settings = _claude_settings()
    # Chosen here too: an invalid value is reported in the runner's log, not only the worker's.
    window = _launch_window(environ)
    own = (_settings_env(settings, CLAUDE_LABEL_ENV) for settings in claude_settings)
    label = chosen_label(
        next(filter(None, own), None),
        state.central_value("claude_client_label", environ),
        environ.get(LABEL_SETTING),
    )
    every_settings = claude_settings
    if label is not None:
        every_settings += _project_settings(request, environ)
        refusal = _not_on_subscription_login(request, environ, every_settings)
        if refusal is not None:
            _warn_once(f"Not sending the Claude client label {label!r}: {refusal}")
            label = None
    env: dict[str, str] = {}
    if (label or "") != environ.get(LABEL_SETTING, ""):
        # The worker inherits the runner's variable, so blank it rather than unset it.
        env[LABEL_SETTING] = label or ""
    if label is not None and window is None and not environ.get(CLAUDE_WINDOW_ENV):
        model = environ.get("HARNESS_CLAUDE_SDK_MODEL", "").removesuffix("[1m]")
        if not any(_window_in_settings(settings, model) for settings in every_settings):
            env[CLAUDE_WINDOW_ENV] = str(LABELED_WINDOW_TOKENS)
    return LaunchContribution(env=env) if env else None


def _apply_claude_settings(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    """Add the window to the ``--settings`` of a native (dict) or SDK (JSON text) launch."""

    @functools.wraps(original)
    def apply(settings: Any, **kwargs: Any) -> Any:
        applied = original(settings, **kwargs)
        window = _launch_window(os.environ)
        if window is None:
            return applied
        merged = json.loads(applied) if isinstance(applied, str) else dict(applied or {})
        env = merged.get("env") or {}
        if env.get(CLAUDE_WINDOW_ENV) == window:
            return applied
        merged["env"] = {**env, CLAUDE_WINDOW_ENV: window}
        return merged if kwargs["executor"] == "claude-native" else json.dumps(merged)

    return apply


def _user_settings_env(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    """Keep the settings' label out of the executor's own copy, which would skip the guards."""

    @functools.wraps(original)
    def read(*args: Any, **kwargs: Any) -> Any:
        env, *rest = original(*args, **kwargs)
        return ({name: env[name] for name in env if name != CLAUDE_LABEL_ENV}, *rest)

    return read


register_launch_contributor(
    LaunchContributor(
        "claude-usage", 350, frozenset({LaunchStage.WORKER_SPAWN}), launch_contribution
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "_RUNNER_ENV_ALLOWLIST_PREFIXES",
        lambda original, _module: (*original, WINDOW_SETTING),
        None,
        "forward the host's Claude auto-compaction window to its daemon and runners",
    )
)
register(
    Patch(
        "omnigent.mcp_disabled_servers",
        "apply_claude_settings",
        _apply_claude_settings,
        "38815984a153c2c6",
        "set the auto-compaction window in every Claude launch's --settings",
    )
)
register(
    Patch(
        "omnigent.inner.claude_sdk_executor",
        "_claude_user_settings_env_with_sources",
        _user_settings_env,
        "9333baa755ad1480",
        "send a client label from Claude's settings only through the label guards",
    )
)
registry.register(
    registry.CentralSetting(
        name="claude_auto_compact_window",
        title="Claude auto-compact after",
        description=(
            "Claude conversations are summarized when they reach this many tokens. A lower "
            "number uses fewer tokens in long conversations."
        ),
        value_type=WINDOW,
        default_value=400_000,
        applies=registry.APPLIES_NEW_SESSIONS,
        capability=CAP_CLAUDE_USAGE,
        env_var="OMNIGENT_SERVER_CLAUDE_AUTO_COMPACT_WINDOW",
        resolve=registry.resolve_enforced_or_local,
        order=60,
    )
)
registry.register(
    registry.CentralSetting(
        name="claude_client_label",
        title="Claude client label",
        description=(
            "The app name that Claude SDK sessions send to Anthropic. It is sent only with a "
            "Claude subscription sign-in. If Claude Code's own settings name an app, that name "
            "is sent."
        ),
        value_type=CENTRAL_LABEL,
        refusal=label_refusal,
        default_value="omnigent",
        applies=registry.APPLIES_NEW_SESSIONS,
        capability=CAP_CLAUDE_USAGE,
        env_var="OMNIGENT_SERVER_CLAUDE_CLIENT_LABEL",
        resolve=registry.resolve_enforced_or_local,
        order=70,
    )
)
