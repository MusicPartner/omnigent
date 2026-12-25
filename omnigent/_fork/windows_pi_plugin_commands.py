"""Pi on Windows: link checks on Claude plugin metadata."""

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_MODULE = "omnigent.inner.pi_claude_plugins"


def _read_plugin_bytes(original: Any, module: Any) -> Any:
    from omnigent.inner import windows_pi

    return windows_pi.wrap_read_bytes_refusing_links(module, original)


register(
    Patch(
        _MODULE,
        "_read_bytes",
        _read_plugin_bytes,
        "79b17001da05afb3",
        "refuse symlinked Claude plugin metadata where O_NOFOLLOW is missing",
    )
)
