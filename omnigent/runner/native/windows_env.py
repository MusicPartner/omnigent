"""Windows-only env-var adjustments for native terminal launches."""

from __future__ import annotations

import functools
import os
from typing import Any


def psmux_claude_env_unset() -> list[str]:
    """Env vars to unset so psmux doesn't break Claude's auth lookup.

    psmux 3.3.8 turns an absent ``CLAUDE_CONFIG_DIR`` into an empty string in
    panes; Claude treats empty as an override and stops finding ``~/.claude``
    auth.
    """
    if not os.environ.get("CLAUDE_CONFIG_DIR"):
        return ["CLAUDE_CONFIG_DIR"]
    return []


def wrap_claude_env_unset(original: Any, module: Any) -> Any:
    """Wrap ``_claude_terminal_env_unset`` to add the psmux names when the module flags Windows."""

    @functools.wraps(original)
    def _claude_terminal_env_unset(*args: Any, **kwargs: Any) -> list[str]:
        env_unset = original(*args, **kwargs)
        if module.IS_WINDOWS:
            env_unset.extend(psmux_claude_env_unset())
        return env_unset

    return _claude_terminal_env_unset
