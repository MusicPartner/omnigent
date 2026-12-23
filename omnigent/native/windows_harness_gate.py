"""Honest per-harness native terminal availability on Windows.

The load-buffer bridges are unverified against psmux's session-owned buffers. Whether
psmux is installed is a separate check, ``omnigent.terminals.psmux.native_terminal_supported``.
"""

from __future__ import annotations

from omnigent._platform import IS_WINDOWS

# Bridges that paste with an untargeted ``load-buffer``; psmux buffers belong to
# a session, so the load could follow another pane. Remove a name here once a
# live check passes to enable that harness on Windows.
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


def ensure_native_harness_available(harness: str) -> None:
    """Fail a native start with the gate's reason when *harness* cannot run on Windows.

    :param harness: Canonical native spelling, e.g. ``"cursor-native"``.
    :raises OmnigentError: ``HARNESS_NOT_CONFIGURED`` carrying the reason text.
    """
    reason = native_harness_unavailable_reason(harness)
    if reason:
        from omnigent.errors import ErrorCode, OmnigentError

        raise OmnigentError(reason, code=ErrorCode.HARNESS_NOT_CONFIGURED)
