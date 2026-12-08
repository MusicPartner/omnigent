"""blast_radius on deletes run through ``find`` actions and interpreter one-liners."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent._fork import patches
from omnigent.policies.builtins.orchestration import blast_radius
from omnigent.policies.windows_shell import _find_roots, _interpreter_code, analyze_command

patches.install()

_TOOLS = ("Bash", "sys_os_shell", "PowerShell")

_DELETES = [
    "find x -delete",
    "find x -exec rm -rf {} +",
    "find x -exec rm {} \\;",
    "find -L x -name '*.tmp' -execdir rm -- {} +",
    "find x -exec sh -c 'rm -rf \"$1\"' _ {} \\;",
    "sudo find x -delete",
    "python -c \"import shutil; shutil.rmtree('x')\"",
    "py -c \"import shutil; shutil.rmtree('x')\"",
    "python3 -c \"import os; os.remove('x')\"",
    "python -c \"from pathlib import Path; Path('x').unlink()\"",
    "python -c \"import os; os.system('rm -rf x')\"",
    "node -e \"require('fs').rmSync('x',{recursive:true})\"",
    "node --eval=\"require('fs').rmdirSync('x')\"",
    "perl -MFile::Path -le 'remove_tree(\"x\")'",
    'ruby -e \'require "fileutils"; FileUtils.rm_rf("x")\'',
    'pwsh -c "Remove-Item -Recurse x"',
    'powershell -Command "Remove-Item -Recurse -Force x"',
]

_NOT_DELETES = [
    'python -c "print(1)"',
    "find . -name x",
    "find . -name x -exec grep -l y {} +",
    'node -e "console.log(1)"',
    "python -m pytest -k rmtree",
]


def _verdict(tool: str, command: str, **options: Any) -> str:  # type: ignore[explicit-any]
    event = {"type": "tool_call", "data": {"name": tool, "arguments": {"command": command}}}
    verdict = blast_radius(**options)(event, {})
    return "ALLOW" if verdict is None else verdict["result"]


@pytest.mark.parametrize("tool", _TOOLS)
@pytest.mark.parametrize("command", _DELETES)
def test_indirect_recursive_deletes_are_risky(tool: str, command: str) -> None:
    assert _verdict(tool, command, risky_action="DENY") == "DENY"
    assert _verdict(tool, command) == "ASK"


@pytest.mark.parametrize("tool", _TOOLS)
@pytest.mark.parametrize("command", _NOT_DELETES)
def test_commands_without_a_delete_stay_allowed(tool: str, command: str) -> None:
    assert _verdict(tool, command, risky_action="DENY") == "ALLOW"


@pytest.mark.parametrize("tool", _TOOLS)
def test_find_delete_of_a_system_directory_is_denied_in_every_mode(tool: str) -> None:
    assert _verdict(tool, "find /etc -delete") == "DENY"
    assert _verdict(tool, "find /etc -delete", gate_pushes=False) == "DENY"


def test_find_maps_to_a_recursive_delete_of_its_roots() -> None:
    assert analyze_command("find a b -delete").commands == ["rm -rf a b"]
    assert analyze_command("find -name x -delete").commands == ["rm -rf ."]
    assert analyze_command("find $dir -delete", powershell=True).commands[-1] == "rm -rf"


@pytest.mark.parametrize(
    ("arguments", "roots"),
    [
        (["a", "b", "-name", "x"], ["a", "b"]),
        (["-L", "-D", "tree", "a", "(", "-name", "x", ")"], ["a"]),
        (["-name", "x"], []),
        (["a", "!", "-name", "x"], ["a"]),
    ],
)
def test_find_roots(arguments: list[str], roots: list[str]) -> None:
    assert _find_roots(arguments) == roots


@pytest.mark.parametrize(
    ("name", "arguments", "code"),
    [
        ("python3", ["-c", "A"], ["A"]),
        ("python", ["-Bc", "A"], ["A"]),
        ("py", ["-3", "-c", "A"], ["A"]),
        ("node", ["--eval=A"], ["A"]),
        ("node", ["-p", "A"], ["A"]),
        ("perl", ["-MFile::Path", "-le", "A"], ["A"]),
        ("ruby", ["-e", "A"], ["A"]),
        ("python", ["script.py", "-c", "A"], ["A"]),
        ("python", ["script.py"], []),
        ("grep", ["-e", "A"], []),
    ],
)
def test_interpreter_code(name: str, arguments: list[str], code: list[str]) -> None:
    assert _interpreter_code(name, arguments) == code
