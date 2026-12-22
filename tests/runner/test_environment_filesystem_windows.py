"""Windows probe routing applied to the filesystem helpers by the fork patch registry."""

from __future__ import annotations

import sys
from typing import Any

import pytest

from omnigent.runner import environment_filesystem
from omnigent.runner.python_probe import ScriptCommand


class _Environment:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any, dict[str, Any]]] = []

    async def shell(self, command: str, **kwargs: Any) -> dict[str, str]:
        self.calls.append(("shell", command, kwargs))
        return {"stdout": "shell"}

    async def launch_command(self, argv: list[str], **kwargs: Any) -> dict[str, str]:
        self.calls.append(("launch", argv, kwargs))
        return {"stdout": "launch"}


@pytest.mark.asyncio
async def test_marked_probe_runs_by_argv_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(environment_filesystem, "IS_WINDOWS", True)
    environment = _Environment()
    command = environment_filesystem._python_script_command("print(1)")
    assert isinstance(command, ScriptCommand)
    result = await environment_filesystem._run_os_env_async(environment.shell, command)
    assert result == {"stdout": "launch"}
    expected = [sys.executable, "-I", "-X", "utf8", "-c", "print(1)"]
    assert environment.calls == [("launch", expected, {})]


@pytest.mark.asyncio
async def test_probe_keeps_the_shell_command_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(environment_filesystem, "IS_WINDOWS", False)
    environment = _Environment()
    command = environment_filesystem._python_script_command("print(1)")
    assert not isinstance(command, ScriptCommand)
    result = await environment_filesystem._run_os_env_async(environment.shell, command)
    assert result == {"stdout": "shell"}
    assert environment.calls == [("shell", command, {})]


@pytest.mark.asyncio
async def test_other_environment_calls_pass_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(environment_filesystem, "IS_WINDOWS", True)
    environment = _Environment()
    await environment_filesystem._run_os_env_async(environment.shell, "echo plain", timeout=3)
    assert environment.calls == [("shell", "echo plain", {"timeout": 3})]


def test_absolute_request_follows_the_platform_path_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(environment_filesystem, "IS_WINDOWS", False)
    assert environment_filesystem.is_absolute_request("/tmp/work")
    assert not environment_filesystem.is_absolute_request("relative/path")
    monkeypatch.setattr(environment_filesystem, "IS_WINDOWS", True)
    # Windows paths as literals: the rule must not depend on the test host's separator.
    assert environment_filesystem.is_absolute_request("C:\\work")
    assert not environment_filesystem.is_absolute_request("relative/path")
    assert not environment_filesystem.is_absolute_request("C:work")


def test_probe_argv_runs_the_interpreter_in_isolated_mode() -> None:
    from omnigent.runner import windows_filesystem

    argv = windows_filesystem._probe_argv("print(1)")
    assert argv[0] == sys.executable
    assert argv[1] == "-I"
    assert argv[-2:] == ["-c", "print(1)"]


@pytest.mark.parametrize(
    "call",
    [
        "os.listdir(folder)",
        "os.scandir(d)",
        "os.stat(path)",
        "os.lstat(path)",
        "os.path.isdir(path)",
        'open(p, "rb")',
    ],
)
def test_a_probe_whose_file_call_was_not_replaced_is_refused(call: str) -> None:
    from omnigent.runner import windows_filesystem

    windows_filesystem._probe_argv(f"import os\nprint('x')  # {call}")
    with pytest.raises(RuntimeError, match="junctions"):
        windows_filesystem._probe_argv(f"import os\nprint({call})")


def test_a_probe_whose_walk_was_not_replaced_is_refused() -> None:
    from omnigent.runner import windows_filesystem

    walk = "import os\nfor entry in os.walk({}):  # os.walk(followlinks=False)\n    print(entry)"
    assert (
        "wr.resolved_walk(walk_root)"
        in windows_filesystem._probe_argv(walk.format("walk_root"))[-1]
    )
    with pytest.raises(RuntimeError, match="junctions"):
        windows_filesystem._probe_argv(walk.format("start"))


@pytest.mark.asyncio
async def test_marked_probe_without_a_launcher_reaches_the_environment_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(environment_filesystem, "IS_WINDOWS", True)
    command = ScriptCommand("python3 -c x", "x")
    seen: list[object] = []

    async def method(*args: object, **kwargs: object) -> dict[str, str]:
        seen.extend(args)
        return {"stdout": "ok"}

    result = await environment_filesystem._run_os_env_async(method, command)
    assert result == {"stdout": "ok"}
    assert len(seen) == 1
    assert seen[0] is command


def test_script_command_survives_copy_deepcopy_and_pickle() -> None:
    import copy
    import pickle

    command = ScriptCommand("python3 -c 'print(1)'", "print(1)")
    for clone in (
        copy.copy(command),
        copy.deepcopy(command),
        pickle.loads(pickle.dumps(command)),
    ):
        assert isinstance(clone, ScriptCommand)
        assert str(clone) == str(command)
        assert clone.script == "print(1)"
