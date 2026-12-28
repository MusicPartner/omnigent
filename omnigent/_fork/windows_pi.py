"""Pi on Windows: its package behind the npm ``pi.CMD`` shim, and links in Claude plugins."""

from __future__ import annotations

import functools
from typing import Any

from omnigent._fork.patches import Patch, register


def _resolve_pi_dist_dir(original: Any, _module: Any) -> Any:
    from omnigent.inner import windows_pi

    windows_resolver = windows_pi.wrap_pi_dist_dir_resolver(original)

    # Wraps on every platform (the guards check it) and passes through off Windows.
    @functools.wraps(original)
    def wrapper(executable: str) -> Any:
        from omnigent._platform import IS_WINDOWS

        return windows_resolver(executable) if IS_WINDOWS else original(executable)

    return wrapper


def _read_plugin_bytes(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_pi

    return windows_pi.wrap_read_bytes_refusing_links(module, original)


register(
    Patch(
        "omnigent.spec.pi_skill_sources",
        "_resolve_pi_dist_dir",
        _resolve_pi_dist_dir,
        "90d629e1627b36dd",
        "find Pi's dist/ from the npm pi.CMD shim, which has no dist parent on Windows",
    )
)
register(
    Patch(
        "omnigent.inner.pi_claude_plugins",
        "_read_bytes",
        _read_plugin_bytes,
        "79b17001da05afb3",
        "refuse symlinked Claude plugin metadata where O_NOFOLLOW is missing",
    )
)
