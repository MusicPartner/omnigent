"""Honest per-harness native terminal availability on Windows.

The load-buffer bridges are unverified against psmux's session-owned buffers. Whether
psmux is installed is a separate check, ``omnigent.terminals.psmux.native_terminal_supported``.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from omnigent._platform import IS_WINDOWS

# Bridges that paste with an untargeted ``load-buffer``; psmux buffers belong to
# a session, so the load could follow another pane. To enable a harness, remove its name
# here and restore its Windows patches (git log -S <name>_native -- omnigent/_fork).
PSMUX_UNVERIFIED_LOAD_BUFFER_HARNESSES: frozenset[str] = frozenset(
    {"antigravity", "cursor", "devin", "goose", "hermes", "kimi", "kiro"}
)

_BASE_ALIASES: dict[str, str] = {"agy": "antigravity"}


def _base_name(harness: str) -> str | None:
    """Return the harness family for a ``<name>-native`` / ``native-<name>`` spelling."""
    name = harness.strip().lower()
    if name.endswith("-native"):
        name = name[: -len("-native")]
    elif name.startswith("native-"):
        name = name[len("native-") :]
    else:
        return None
    return _BASE_ALIASES.get(name, name)


def native_harness_unavailable_reason(harness: str, *, windows: bool | None = None) -> str | None:
    """Return why a native *harness* cannot run on Windows, or ``None`` when it can.

    :param harness: Canonical native spelling, e.g. ``"cursor-native"``.
    :param windows: Whether the host is native Windows (default: this module's ``IS_WINDOWS``,
        read at call time); POSIX always returns ``None``.
    """
    if not (IS_WINDOWS if windows is None else windows):
        return None
    base = _base_name(harness)
    if base is None:
        return None
    if base in PSMUX_UNVERIFIED_LOAD_BUFFER_HARNESSES:
        return (
            f"Native {base} is not available on Windows yet: its input paste uses an "
            "untargeted tmux load-buffer, which psmux scopes to a session and could "
            "deliver to the wrong pane. Use an SDK harness or the web UI."
        )
    return None


def wrap_harness_setup_hint(
    original: Callable[[str | None], str],
) -> Callable[[str | None], str]:
    """Name why Windows cannot run a native harness where upstream suggests an install.

    Readiness answers a bare ``False`` for both reasons below, so the launch refusal would
    otherwise tell the user to install a CLI that may well be there.

    :param original: Upstream's ``harness_setup_hint``.
    """

    @functools.wraps(original)
    def harness_setup_hint(harness: str | None) -> str:
        from omnigent.harness_aliases import NATIVE_HARNESSES, canonicalize_harness

        canonical = canonicalize_harness(harness)
        if IS_WINDOWS and canonical is not None and canonical in NATIVE_HARNESSES:
            reason = native_harness_unavailable_reason(canonical, windows=True)
            if reason:
                return reason.rstrip(".")
            from omnigent.cli_invocation import cli_invocation
            from omnigent.terminals.psmux import native_terminal_supported

            if not native_terminal_supported():
                return (
                    "psmux was not found on PATH: run "
                    f"`{cli_invocation(name='omni')} prerequisites --fix` on that machine"
                )
        return original(harness)

    return harness_setup_hint


def wrap_normalize_extra_args(
    original: Callable[..., tuple[str, ...]],
) -> Callable[..., tuple[str, ...]]:
    """Refuse a launch command Windows cannot run, before it creates a session.

    Every ``run_<name>_native`` reads its arguments here first, so one check covers the
    command, ``run --harness`` and a resume.

    :param original: Upstream's ``normalize_extra_args``.
    """

    @functools.wraps(original)
    def normalize_extra_args(*, legacy_param: str, **kwargs: Any) -> tuple[str, ...]:
        reason = native_harness_unavailable_reason(f"{legacy_param.removesuffix('_args')}-native")
        if reason:
            import click

            raise click.ClickException(reason)
        return original(legacy_param=legacy_param, **kwargs)

    return normalize_extra_args


def wrap_resolve_hook(original: Callable[..., Any]) -> Callable[..., Any]:
    """Give a harness Windows cannot run a terminal hook that fails with the gate's reason.

    :param original: Upstream's ``resolve_hook``.
    """

    @functools.wraps(original)
    def resolve_hook(provider: Any, hook: str) -> Any:
        harness = f"{provider.key}-native"
        if hook != "auto_create_terminal" or native_harness_unavailable_reason(harness) is None:
            return original(provider, hook)

        async def refuse(_ctx: Any) -> None:
            ensure_native_harness_available(harness)

        return refuse

    return resolve_hook


def ensure_native_harness_available(harness: str) -> None:
    """Fail a native start with the gate's reason when *harness* cannot run on Windows.

    :param harness: Canonical native spelling, e.g. ``"cursor-native"``.
    :raises OmnigentError: ``HARNESS_NOT_CONFIGURED`` carrying the reason text.
    """
    reason = native_harness_unavailable_reason(harness)
    if reason:
        from omnigent.errors import ErrorCode, OmnigentError

        raise OmnigentError(reason, code=ErrorCode.HARNESS_NOT_CONFIGURED)
