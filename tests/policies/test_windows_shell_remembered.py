"""A shell command that was read before gives the same findings and verdicts as a first reading."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from omnigent._fork import patches
from omnigent.policies import windows_shell
from omnigent.policies.builtins.github import github_policy
from omnigent.policies.builtins.orchestration import blast_radius, worktree_guard
from omnigent.policies.builtins.working_dir import block_working_dir_changes
from omnigent.policies.windows_shell import analyze_command
from tests.policies import test_windows_shell_bypasses, test_windows_shell_policies

patches.install()

_OPTIONS = ("powershell", "skip_path_heads", "strip_prefixes", "keep_drive")
_BLAST = blast_radius(risky_action="DENY")
_GUARD = worktree_guard()
_POLICIES = (
    lambda event: _BLAST(event, {}),
    github_policy(write_repos=[]),
    lambda event: _GUARD(event, {}),
    block_working_dir_changes(),
)


def _commands_in(value: object) -> Iterator[str | tuple[str, ...]]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        if len(value) > 1 and all(isinstance(part, str) for part in value):
            yield tuple(value)  # an argv; one of a single part is read as that text
        for item in value:
            yield from _commands_in(item)


def _commands_of(module: ModuleType) -> Iterator[str | tuple[str, ...]]:
    """Every text in the module's source, and every parameter its tests are run with."""
    for node in ast.walk(ast.parse(Path(str(module.__file__)).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Constant):
            yield from _commands_in(node.value)
    for test in vars(module).values():
        for mark in getattr(test, "pytestmark", ()):
            if mark.name == "parametrize":
                for case in mark.args[1]:
                    yield from _commands_in(getattr(case, "values", case))


def _length(command: str | tuple[str, ...]) -> int:
    return len(command) if isinstance(command, str) else sum(map(len, command))


# A longer text is never remembered; the last test covers that.
_COMMANDS = sorted(
    (
        command
        for command in {
            *_commands_of(test_windows_shell_bypasses),
            *_commands_of(test_windows_shell_policies),
        }
        if _length(command) <= windows_shell._LONGEST_REMEMBERED
    ),
    key=repr,
)
_SHORT = [command for command in _COMMANDS if _length(command) < 5_000]


def _findings(analysis: windows_shell.ShellAnalysis) -> tuple[list[str], list[str], list[str]]:
    return analysis.commands, analysis.unanalysable, analysis.disk_destruction


@pytest.fixture(autouse=True)
def _nothing_remembered() -> Iterator[None]:
    windows_shell._read_command.cache_clear()
    yield
    windows_shell._read_command.cache_clear()


@pytest.mark.parametrize("switched_on", [(), *((option,) for option in _OPTIONS), _OPTIONS])
def test_a_remembered_command_has_the_findings_of_a_first_reading(
    switched_on: tuple[str, ...],
) -> None:
    options = {option: option in switched_on for option in _OPTIONS}
    assert len(_SHORT) > 1_000
    for command in _SHORT if switched_on else _COMMANDS:
        expected = tuple(
            map(list, windows_shell._read_command.__wrapped__(command, *options.values()))
        )
        for _ in range(2):
            analysis = analyze_command(command, **options)
            assert _findings(analysis) == expected, (command, options)
            for found in _findings(analysis):  # as a policy does with its own copy
                found.append("added by a caller")


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
def test_a_policy_gives_the_same_verdict_after_another_one_read_the_command(tool: str) -> None:
    for command in _SHORT:
        event: dict[str, Any] = {  # type: ignore[explicit-any]
            "type": "tool_call",
            "data": {"name": tool, "arguments": {"command": command}},
        }
        first = []
        for policy in _POLICIES:
            windows_shell._read_command.cache_clear()
            first.append(policy(event))
        assert [policy(event) for policy in _POLICIES] == first, (command, tool)


def test_only_the_last_commands_of_ordinary_length_are_remembered() -> None:
    longest = "a" * windows_shell._LONGEST_REMEMBERED
    analyze_command(longest + "a")
    analyze_command([longest, "a"])
    assert windows_shell._read_command.cache_info().currsize == 0
    analyze_command(longest)
    assert windows_shell._read_command.cache_info().currsize == 1
    for number in range(windows_shell._MOST_REMEMBERED + 5):
        analyze_command(f"git show {number}")
    assert windows_shell._read_command.cache_info().currsize == windows_shell._MOST_REMEMBERED
