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

from omnigent.native.mux import run_reaching_mux, terminal_mux_program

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
        if "attach" not in args:
            return await asyncio.create_subprocess_exec(program, *args[1:], **kwargs)
        modes = {name: _console_mode(name) for name in _CONSOLE}
        process = await asyncio.create_subprocess_exec(program, *args[1:], **kwargs)
        return _ConsoleAttach(process, (program, *args[1:]), modes)

    return _ModuleProxy(real_asyncio, {"create_subprocess_exec": create_subprocess_exec})


_CONSOLE = ("CONIN$", "CONOUT$")


def _console_mode(name: str, new: int | None = None) -> int | None:
    """Read the mode of this console's input or output, after setting it to *new* if given.

    :param name: ``"CONIN$"`` or ``"CONOUT$"``.
    :returns: The mode, or ``None`` when the process has no console.
    """
    import ctypes
    import os

    try:
        fd = os.open(name, os.O_RDWR)
    except OSError:
        return None
    try:
        import msvcrt

        handle = ctypes.c_void_p(msvcrt.get_osfhandle(fd))  # type: ignore[attr-defined]
        kernel32: Any = vars(ctypes)["WinDLL"]("kernel32")
        if new is not None:
            kernel32.SetConsoleMode(handle, ctypes.c_uint32(new))
        mode = ctypes.c_uint32()
        return mode.value if kernel32.GetConsoleMode(handle, ctypes.byref(mode)) else None
    finally:
        os.close(fd)


class _ConsoleAttach:
    """An attach process that leaves the console as it found it, however it ends.

    psmux leaves the console raw even after a normal detach: without Ctrl+C, echo and line
    input. A killed client also stays on its other screen, so it is asked to detach first.
    """

    def __init__(
        self, process: Any, attach: tuple[Any, ...], modes: dict[str, int | None]
    ) -> None:
        self._process = process
        self._detach = [*attach[: attach.index("attach")], "detach-client", "-s", attach[-1]]
        self._modes = modes
        self._asked = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._process, name)

    def terminate(self) -> None:
        self._end(self._process.terminate)

    def kill(self) -> None:
        self._end(self._process.kill)

    async def wait(self) -> int:
        """Wait for the client; a cancelled wait ends it, since some callers only wait."""
        import asyncio
        import contextlib

        try:
            code: int = await self._process.wait()
            return code
        except BaseException:
            self.terminate()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._process.wait(), 5)
            raise
        finally:
            self._restore()

    def _end(self, stop: Callable[[], None]) -> None:
        import subprocess

        try:
            if self._asked:  # and it is still here
                stop()
                return
            self._asked = True
            try:
                subprocess.run(self._detach, check=True, capture_output=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                stop()
        finally:
            self._restore()

    def _restore(self) -> None:
        for name, mode in self._modes.items():
            if mode is not None:
                _console_mode(name, mode)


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
        if not flag():
            return real_run(*call_args, **kwargs)
        return run_reaching_mux(lambda: real_run(*call_args, **kwargs))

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
