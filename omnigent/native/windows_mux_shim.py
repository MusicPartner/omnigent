"""Module proxies that point tmux command lines at the host multiplexer on Windows.

Upstream modules spawn ``tmux`` through ``asyncio.create_subprocess_exec`` and look it up
with ``shutil.which``. Replacing those module globals with a proxy keeps the upstream
source untouched; the rewrite is active only while the owner's Windows flag is set.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from omnigent.native.mux import terminal_mux_program


class _ModuleProxy:
    """Delegate every attribute to the real module except the explicit overrides."""

    def __init__(self, real: Any, overrides: dict[str, Any]) -> None:
        object.__setattr__(self, "_real", real)
        for name, value in overrides.items():
            object.__setattr__(self, name, value)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_real"), name)


def _mux_name(name: Any, flag: Callable[[], bool]) -> Any:
    """Return the host multiplexer for the literal ``"tmux"`` when ``flag`` is set."""
    if name == "tmux" and flag():
        return terminal_mux_program(windows=True)
    return name


def proxy_asyncio(real_asyncio: Any, flag: Callable[[], bool]) -> Any:
    """Return an ``asyncio`` stand-in whose subprocess spawns use the host multiplexer.

    :param real_asyncio: The ``asyncio`` module.
    :param flag: Reads the owner's Windows flag at call time.
    """

    async def create_subprocess_exec(*args: Any, **kwargs: Any) -> Any:
        import asyncio

        if args:
            args = (_mux_name(args[0], flag), *args[1:])
        return await asyncio.create_subprocess_exec(*args, **kwargs)

    return _ModuleProxy(real_asyncio, {"create_subprocess_exec": create_subprocess_exec})


def proxy_shutil(real_shutil: Any, flag: Callable[[], bool]) -> Any:
    """Return a ``shutil`` stand-in whose ``which("tmux")`` finds the host multiplexer.

    :param real_shutil: The ``shutil`` module.
    :param flag: Reads the owner's Windows flag at call time.
    """

    def which(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        import shutil

        return shutil.which(_mux_name(cmd, flag), *args, **kwargs)

    return _ModuleProxy(real_shutil, {"which": which})
