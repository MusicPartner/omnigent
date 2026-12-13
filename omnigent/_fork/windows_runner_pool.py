"""Opt-in pool of pre-started runner processes (the ``runner_pool`` release feature).

``HostProcess._spawn_runner_proc`` is wrapped in ``windows_text_encoding``, which
composes :func:`wrap_spawn` with its own wrapper (one patch per key). The pool's
lifetime needs no patch: ``omnigent.host.windows_daemon.run_host`` owns it.
"""

from __future__ import annotations

from typing import Any


def wrap_spawn(original: Any, module: Any) -> Any:
    from omnigent.host import windows_runner_pool

    return windows_runner_pool.wrap_spawn_runner_proc(original, module)
