"""Windows self-upgrade command splitting."""

from __future__ import annotations

import shlex
import sys

import pytest

from omnigent import windows_update
from omnigent.native.shell import split_command


def test_unsplittable_posix_command_falls_back_to_the_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    seen: list[str] = []
    run = windows_update.wrap_run_upgrade(
        lambda command, *args, **kwargs: seen.append(command) or 0
    )
    command = r'"C:\Program Files\Python\" -m pip install x'
    assert run(command) == 0
    assert seen and "pip" in seen[0]


def test_pip_prefix_keeps_an_interpreter_path_with_quotes_and_spaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.native import shell as native_shell

    interpreter = r"C:\Tools\it's here\App Data\python.exe"
    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    monkeypatch.setattr(native_shell, "IS_WINDOWS", True)
    monkeypatch.setattr(sys, "executable", interpreter)
    # Upstream's prefix: the interpreter POSIX-quoted, then "-m pip".
    upstream = lambda: f"{shlex.quote(interpreter)} -m pip"  # noqa: E731
    pip = windows_update.wrap_pip_invocation(upstream)

    assert split_command(pip(), windows=True) == [interpreter.replace("\\", "/"), "-m", "pip"]
