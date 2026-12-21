"""Windowless interpreter for hook commands that a console-less process starts on Windows."""

from __future__ import annotations

from pathlib import Path


def windowless_python(python: str) -> str:
    """
    Return the ``pythonw.exe`` beside a ``python.exe``, or *python* when there is none.

    Codex starts each hook from a process that can have no console, and a console
    interpreter then opens a console window (a Windows Terminal window when that is the
    default terminal) for every tool call. ``pythonw.exe`` reads stdin and writes stdout
    through the pipes the caller gives it, and attaches to no console.

    :param python: Interpreter path, e.g. ``"C:/venv/Scripts/python.exe"``.
    :returns: e.g. ``"C:/venv/Scripts/pythonw.exe"``.
    """
    path = Path(python)
    if path.name.casefold() != "python.exe":
        return python
    windowless = path.with_name("pythonw.exe")
    return str(windowless) if windowless.is_file() else python
