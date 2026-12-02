"""Honest per-harness native terminal availability on Windows.

Harnesses that hard-code ``tmux`` only work when it resolves to psmux's alias,
and the load-buffer bridges are unverified against psmux's session-owned buffers.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable

from omnigent._platform import IS_WINDOWS

# Bridges that paste with an untargeted ``load-buffer``; psmux buffers belong to
# a session, so the load could follow another pane. Remove a name here once a
# live check passes to enable that harness on Windows.
PSMUX_UNVERIFIED_LOAD_BUFFER_HARNESSES: frozenset[str] = frozenset(
    {"antigravity", "cursor", "devin", "goose", "hermes", "kimi", "kiro"}
)

# Mux-aware natives: they build their multiplexer command from the host mux, not a literal.
_MUX_AWARE_HARNESSES: frozenset[str] = frozenset({"claude", "codex"})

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


def _same_dir(left: str, right: str) -> bool:
    return os.path.normcase(os.path.realpath(left)) == os.path.normcase(os.path.realpath(right))


def tmux_alias_is_psmux(which: Callable[[str], str | None] | None = None) -> bool:
    """Whether ``tmux`` on PATH lives in the same directory as ``psmux``."""
    find = which or shutil.which
    tmux, psmux = find("tmux"), find("psmux")
    if not tmux or not psmux:
        return False
    return _same_dir(os.path.dirname(tmux), os.path.dirname(psmux))


def native_harness_unavailable_reason(
    harness: str,
    *,
    windows: bool | None = None,
    which: Callable[[str], str | None] | None = None,
) -> str | None:
    """Return why a native *harness* cannot run on Windows, or ``None`` when it can.

    :param harness: Canonical native spelling, e.g. ``"cursor-native"``.
    :param windows: Whether the host is native Windows (default: this module's ``IS_WINDOWS``,
        read at call time); POSIX always returns ``None``.
    :param which: Executable resolver override for tests.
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
    if base not in _MUX_AWARE_HARNESSES and not tmux_alias_is_psmux(which):
        return (
            f"Native {base} calls `tmux` directly, but `tmux` on PATH is not psmux's "
            "alias. Install psmux so tmux.exe sits next to psmux.exe and is on PATH."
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
