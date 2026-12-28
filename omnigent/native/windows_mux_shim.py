"""Module proxies that point tmux command lines at the host multiplexer on Windows.

Upstream modules spawn ``tmux`` through ``asyncio.create_subprocess_exec`` and look it up
with ``shutil.which``. Replacing those module globals with a proxy keeps the upstream
source untouched; the rewrite is active only while the owner's Windows flag is set.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Callable
from typing import Any

from omnigent.native.mux import terminal_mux_program

# A psmux client that inherits this from a pane exits at once, without a message.
_NESTED_SESSION_ENV = "PSMUX_SESSION"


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

        program = _mux_name(args[0], flag) if args else None
        if program is None or program == args[0]:
            return await asyncio.create_subprocess_exec(*args, **kwargs)
        if kwargs.get("env"):
            env = kwargs["env"].items()
            kwargs["env"] = {name: text for name, text in env if name != _NESTED_SESSION_ENV}
        process = await asyncio.create_subprocess_exec(program, *args[1:], **kwargs)
        if "attach" in args:
            process.kill = functools.partial(_end_attach, process.kill, (program, *args[1:]))
        return process

    return _ModuleProxy(real_asyncio, {"create_subprocess_exec": create_subprocess_exec})


def _end_attach(kill: Callable[[], None], attach: tuple[Any, ...]) -> None:
    """Detach the console instead: a killed psmux client leaves it raw on its other screen.

    Upstream kills the client once the terminal's program has ended.
    """
    import subprocess

    at = attach.index("attach")
    detach = [*attach[:at], "detach-client", "-s", attach[-1]]
    try:
        subprocess.run(detach, check=True, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        kill()


def wrap_attach_check(original: Callable[[Any], Any], flag: Callable[[], bool]) -> Any:
    """Let upstream's check for a local terminal find psmux's, which has no socket file.

    :param original: The harness's check; it asks whether ``prepared.tmux_socket`` exists.
    :param flag: Reads the owner's Windows flag at call time.
    """

    @functools.wraps(original)
    def check(prepared: Any) -> Any:
        from omnigent.terminals.psmux import PSMUX_OWNER_FILENAME

        if flag() and prepared.tmux_socket is not None:
            owner = prepared.tmux_socket.with_name(PSMUX_OWNER_FILENAME)
            if owner.exists():
                prepared = dataclasses.replace(prepared, tmux_socket=owner)
        return original(prepared)

    return check


def proxy_subprocess(real_subprocess: Any, flag: Callable[[], bool]) -> Any:
    """Return a ``subprocess`` stand-in whose ``run`` of a tmux argv uses the host multiplexer.

    :param real_subprocess: The ``subprocess`` module.
    :param flag: Reads the owner's Windows flag at call time.
    """

    def run(*args: Any, **kwargs: Any) -> Any:
        import subprocess

        call_args: tuple[Any, ...] = args
        if args and isinstance(args[0], list | tuple) and args[0]:
            call_args = ([_mux_name(args[0][0], flag), *args[0][1:]], *args[1:])
        real_run: Callable[..., Any] = subprocess.run
        return real_run(*call_args, **kwargs)

    return _ModuleProxy(real_subprocess, {"run": run})


def proxy_shutil(real_shutil: Any, flag: Callable[[], bool]) -> Any:
    """Return a ``shutil`` stand-in whose ``which("tmux")`` finds the host multiplexer.

    :param real_shutil: The ``shutil`` module.
    :param flag: Reads the owner's Windows flag at call time.
    """

    def which(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        import shutil

        return shutil.which(_mux_name(cmd, flag), *args, **kwargs)

    return _ModuleProxy(real_shutil, {"which": which})
