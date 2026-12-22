"""Limit what Omnigent's Claude sessions use: the auto-compaction window and the client label.

``OMNIGENT_CLAUDE_AUTO_COMPACT_WINDOW`` on the host (tokens, plain digits) is the window of
claude-native and claude-sdk sessions. It goes into the ``env`` of the launch's ``--settings``,
the one place that beats an inherited ``CLAUDE_CODE_AUTO_COMPACT_WINDOW`` and the user's
settings files. Unset, Claude Code decides.

A claude-sdk session's client label comes from ``CLAUDE_CODE_ENTRYPOINT`` in Claude Code's user
or managed settings, which Claude Code does not read there itself, else from
``OMNIGENT_CLAUDE_CODE_ENTRYPOINT``. It is sent only on a Claude subscription login: with other
credentials the API refuses an unknown label. A label alone raises the window to 1M tokens, so
one is set with it. This is decided at ``WORKER_SPAWN``: a sandboxed CLI's launcher fixes its
environment when the worker builds its executor, before the ``AGENT_PROCESS`` stage.
"""

from __future__ import annotations

import functools
import json
import logging
import os
from collections.abc import Callable, Mapping
from typing import Any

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
MIN_WINDOW_TOKENS = 100_000
MAX_WINDOW_TOKENS = 1_000_000
LABELED_WINDOW_TOKENS = 400_000
ANTHROPIC_CLIENT_LABELS = frozenset({"cli", "claude-vscode", "claude-desktop"})


@functools.cache
def _warn_once(message: str) -> None:
    """Log *message* once per process; a session composes its launch on every turn."""
    _logger.warning(message)


def validate_window(value: object) -> str:
    """The window *value* names, as Claude Code reads it on every version: plain digits.

    :raises ValueError: *value* is not a whole number in the accepted range.
    """
    text = str(value).strip()
    if text.isascii() and text.isdigit():
        tokens = int(text)
        if MIN_WINDOW_TOKENS <= tokens <= MAX_WINDOW_TOKENS:
            return str(tokens)
    raise ValueError(
        f"set a whole number of tokens from {MIN_WINDOW_TOKENS} to {MAX_WINDOW_TOKENS}, "
        "for example 400000"
    )


def validate_label(value: object) -> str:
    """The client label *value* names.

    :raises ValueError: *value* is not printable text, or names one of Anthropic's own clients.
    """
    text = str(value).strip()
    if not text or not text.isprintable():
        raise ValueError("a client label must be printable text")
    if text.lower() in ANTHROPIC_CLIENT_LABELS:
        raise ValueError("it names one of Anthropic's own clients")
    return text


def _first_valid(
    what: str, values: tuple[object | None, ...], validate: Callable[[object], str]
) -> str | None:
    """The first value that is set. An invalid one is reported and nothing takes its place."""
    value = next((value for value in values if value is not None and value != ""), None)
    if value is None:
        return None
    try:
        return validate(value)
    except ValueError as error:
        _warn_once(f"Ignoring the {what} {value!r}: {error}")
        return None


def chosen_window(central: object | None, local: str | None) -> str | None:
    """Omnigent's auto-compaction window: the enforced value, else the host's, else ``None``."""
    return _first_valid(f"Claude window ({WINDOW_SETTING})", (central, local), validate_window)


def chosen_label(claude: str | None, central: object | None, local: str | None) -> str | None:
    """The client label asked for; the launch's sign-in decides whether it is sent.

    :param claude: The label in Claude Code's own settings, which wins.
    :param central: The enforced value.
    :param local: The host's value.
    """
    return _first_valid(
        f"Claude client label ({LABEL_SETTING})", (claude, central, local), validate_label
    )


def _claude_settings() -> tuple[dict[str, Any], ...]:
    """Claude Code's managed and user settings, the ones that win first."""
    from omnigent.onboarding import ambient

    found = (ambient.read_claude_managed_settings(), ambient.read_claude_user_settings())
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

    An ``ANTHROPIC_API_KEY`` in the environment does not count: the executor removes it.
    """
    from omnigent.harnesses.claude_native.main import claude_ambient_transport
    from omnigent.onboarding import ambient

    if request.route is not None:
        return "the session uses a managed connection"
    if environ.get("HARNESS_CLAUDE_SDK_GATEWAY", "").strip().lower() in ("1", "true", "yes"):
        return "the session uses a gateway or a custom base URL"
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
    if claude_ambient_transport().leaves_login():
        return "Claude Code is set up for a gateway, a cloud provider or a custom base URL"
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
    window = chosen_window(None, environ.get(WINDOW_SETTING))
    own = (_settings_env(settings, CLAUDE_LABEL_ENV) for settings in claude_settings)
    label = chosen_label(next(filter(None, own), None), None, environ.get(LABEL_SETTING))
    if label is not None:
        refusal = _not_on_subscription_login(request, environ, claude_settings)
        if refusal is not None:
            _warn_once(f"Not sending the Claude client label {label!r}: {refusal}")
            label = None
    env: dict[str, str] = {}
    if (label or "") != environ.get(LABEL_SETTING, ""):
        # The worker inherits the runner's variable, so blank it rather than unset it.
        env[LABEL_SETTING] = label or ""
    if label is not None and window is None and not environ.get(CLAUDE_WINDOW_ENV):
        model = environ.get("HARNESS_CLAUDE_SDK_MODEL", "").removesuffix("[1m]")
        if not any(_window_in_settings(settings, model) for settings in claude_settings):
            env[CLAUDE_WINDOW_ENV] = str(LABELED_WINDOW_TOKENS)
    return LaunchContribution(env=env) if env else None


def _apply_claude_settings(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    """Add the window to the ``--settings`` of a native (dict) or SDK (JSON text) launch."""

    @functools.wraps(original)
    def apply(settings: Any, **kwargs: Any) -> Any:
        applied = original(settings, **kwargs)
        window = chosen_window(None, os.environ.get(WINDOW_SETTING))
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
