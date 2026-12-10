"""Opt-in pool of pre-started runner processes (the ``runner_pool`` release feature).

``HostProcess._spawn_runner_proc`` is wrapped in ``windows_text_encoding``, which
composes :func:`wrap_spawn` with its own wrapper (one patch per key).
"""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def wrap_spawn(original: Any, module: Any) -> Any:
    from omnigent.host import windows_runner_pool

    return windows_runner_pool.wrap_spawn_runner_proc(original, module)


def _run(original: Any, module: Any) -> Any:
    from omnigent.host import windows_runner_pool

    return windows_runner_pool.wrap_run(original)


register(
    Patch(
        "omnigent.host.connect",
        "HostProcess.run",
        _run,
        "3b0560a0df4d5565",
        "keep a pool of idle runner processes for the life of the host loop",
    )
)
