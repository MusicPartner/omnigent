"""Limit what Omnigent's Claude sessions use: the auto-compaction window and the client label.

``OMNIGENT_CLAUDE_AUTO_COMPACT_WINDOW`` on the host (tokens, plain digits) becomes Claude
Code's ``CLAUDE_CODE_AUTO_COMPACT_WINDOW`` in claude-native and claude-sdk sessions, unless
that variable is already set. Unset, nothing changes.

``OMNIGENT_CLAUDE_CODE_ENTRYPOINT`` (claude-sdk only) is kept only on a Claude subscription
login: with other credentials the API refuses an unknown label. A kept label also gets the
window Claude Code would pick without one, because a label alone raises it to 1M tokens.
Both are decided at ``WORKER_SPAWN``: a sandboxed CLI's launcher fixes its environment when
the worker builds its executor, before the ``AGENT_PROCESS`` stage.
"""

from __future__ import annotations

import functools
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
# Claude Code raises a smaller value to this; a larger one is capped at the model's context.
MIN_WINDOW_TOKENS = 100_000
LABELED_WINDOW_TOKENS = 400_000
ANTHROPIC_CLIENT_LABELS = frozenset({"cli", "claude-vscode", "claude-desktop"})
_LAUNCHES = {
    (LaunchStage.WORKER_SPAWN, "claude-sdk"),
    (LaunchStage.NATIVE_LAUNCH, "claude-native"),
}


@functools.cache
def _warn_once(message: str) -> None:
    """Log *message* once per process; a session composes its launch on every turn."""
    _logger.warning(message)


def validate_window(value: object) -> str:
    """The window *value* names, as Claude Code reads it on every version: plain digits.

    :raises ValueError: *value* is not a whole number of at least ``MIN_WINDOW_TOKENS``.
    """
    text = str(value).strip()
    if text.isascii() and text.isdigit() and int(text) >= MIN_WINDOW_TOKENS:
        return str(int(text))
    raise ValueError(
        f"set a whole number of tokens, at least {MIN_WINDOW_TOKENS}, for example 400000"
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


def _chosen(
    name: str, central: object | None, local: str | None, validate: Callable[[object], str]
) -> str | None:
    """The enforced *central* value, else the host's *local* one; an invalid one is reported."""
    value = local if central is None else central
    if value is None or value == "":
        return None
    try:
        return validate(value)
    except ValueError as error:
        _warn_once(f"Ignoring {name}={value!r}: {error}")
        return None


def chosen_window(central: object | None, local: str | None) -> str | None:
    """The auto-compaction window to apply, or ``None``; Claude Code's own variable beats it."""
    return _chosen(WINDOW_SETTING, central, local, validate_window)


def chosen_label(central: object | None, local: str | None) -> str | None:
    """The client label asked for, or ``None``; the launch's sign-in decides if it is sent."""
    return _chosen(LABEL_SETTING, central, local, validate_label)


def _not_on_subscription_login(request: LaunchRequest, environ: Mapping[str, str]) -> str | None:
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
    for settings in (ambient.read_claude_managed_settings(), ambient.read_claude_user_settings()):
        if settings is None:
            continue
        if settings.get("apiKeyHelper"):
            return "Claude Code's settings name an apiKeyHelper"
        env = settings.get("env")
        if isinstance(env, dict) and (
            env.get("ANTHROPIC_API_KEY") or env.get("ANTHROPIC_AUTH_TOKEN")
        ):
            return "Claude Code's settings carry an API credential"
    if claude_ambient_transport().leaves_login():
        return "Claude Code is set up for a gateway, a cloud provider or a custom base URL"
    if not environ.get("CLAUDE_CODE_OAUTH_TOKEN") and not ambient._claude_login_detected():
        return "no Claude subscription login was found"
    return None


def _sent_label(label: str | None, request: LaunchRequest, environ: Mapping[str, str]) -> str:
    """*label* when this launch may send it, else an empty string."""
    refusal = _not_on_subscription_login(request, environ) if label else None
    if refusal is not None:
        _warn_once(f"Not sending the {LABEL_SETTING} label {label!r}: {refusal}")
    return label if label and refusal is None else ""


def launch_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """The window and label changes for a Claude launch; ``None`` when neither is configured."""
    if (request.stage, request.harness) not in _LAUNCHES:
        return None
    environ = {**os.environ, **(request.env or {})}
    env: dict[str, str] = {}
    window = chosen_window(None, environ.get(WINDOW_SETTING))
    if request.stage is LaunchStage.WORKER_SPAWN:
        label = _sent_label(chosen_label(None, environ.get(LABEL_SETTING)), request, environ)
        if label:
            window = window or str(LABELED_WINDOW_TOKENS)
        if label != environ.get(LABEL_SETTING, ""):
            # The worker inherits the runner's variable, so blank it rather than unset it.
            env[LABEL_SETTING] = label
    if window is not None:
        # Repeat an explicit value: a terminal may start under a runner that lacks it.
        env[CLAUDE_WINDOW_ENV] = environ.get(CLAUDE_WINDOW_ENV) or window
    return LaunchContribution(env=env) if env else None


def _forwarded_names(original: tuple[str, ...], _module: Any) -> tuple[str, ...]:
    """Forward the setting to runners and, while it is set, the explicit value that beats it."""
    explicit = (CLAUDE_WINDOW_ENV,) if os.environ.get(WINDOW_SETTING) else ()
    return (*original, WINDOW_SETTING, *explicit)


register_launch_contributor(
    LaunchContributor(
        "claude-usage",
        350,
        frozenset({LaunchStage.WORKER_SPAWN, LaunchStage.NATIVE_LAUNCH}),
        launch_contribution,
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "_RUNNER_ENV_ALLOWLIST_PREFIXES",
        _forwarded_names,
        None,
        "forward the host's Claude auto-compaction window to its daemon and runners",
    )
)
