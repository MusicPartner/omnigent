"""``worktree_guard`` denies every Codex native write shape aimed outside the worktree."""

from __future__ import annotations

from typing import Any

import pytest

from omnigent._fork import patches
from omnigent.policies.builtins.orchestration import worktree_guard
from omnigent.policies.windows_shell_writes import shell_write_targets

patches.install()

_OUTSIDE = "C:\\outside\\out.txt"


def _patch(header: str) -> str:
    return f"*** Begin Patch\n{header}\n+x\n*** End Patch"


def _verdict(tool: str, arguments: dict[str, Any]) -> str:  # type: ignore[explicit-any]
    event = {"type": "tool_call", "data": {"name": tool, "arguments": arguments}}
    verdict = worktree_guard()(event, {})
    return "ALLOW" if verdict is None else verdict["result"]


@pytest.mark.parametrize(
    "header",
    [
        f"*** Add File: {_OUTSIDE}",
        f"*** Update File: {_OUTSIDE}",
        f"*** Delete File: {_OUTSIDE}",
        f"*** Add File: src/a.py\n*** Move to: {_OUTSIDE}",
        "*** Add File: /tmp/outside.txt",
    ],
)
@pytest.mark.parametrize("tool", ["apply_patch", "Bash"])
def test_apply_patch_to_an_outside_path_is_denied(tool: str, header: str) -> None:
    patch = _patch(header)
    command = patch if tool == "apply_patch" else f"apply_patch <<'EOF'\n{patch}\nEOF"
    assert _verdict(tool, {"command": command}) == "DENY"


@pytest.mark.parametrize("tool", ["shell", "shell_command", "PowerShell", "Bash", "exec_command"])
@pytest.mark.parametrize(
    "command",
    [
        f"echo hi > {_OUTSIDE}",
        f"echo hi >> {_OUTSIDE}",
        f"echo hi >{_OUTSIDE}",
        f"Set-Content -Path {_OUTSIDE} -Value hi",
        f"Set-Content {_OUTSIDE} hi",
        f"'hi' | Out-File {_OUTSIDE}",
        f"Out-File -FilePath {_OUTSIDE} -InputObject hi",
        f"Add-Content {_OUTSIDE} hi",
        f"New-Item -ItemType File -Path {_OUTSIDE}",
        f"Copy-Item src.txt {_OUTSIDE}",
        f"Move-Item src.txt {_OUTSIDE}",
        f"cp src.txt {_OUTSIDE}",
        "cp src.txt /tmp/out.txt",
        "echo hi | tee /tmp/out.txt",
        "cat > /tmp/out.txt <<'EOF'\nhi\nEOF",
        f'powershell -NoProfile -Command "Set-Content {_OUTSIDE} hi"',
        "cd repo && echo hi > C:/outside/out.txt",
    ],
)
def test_shell_write_to_an_outside_path_is_denied(tool: str, command: str) -> None:
    assert _verdict(tool, {"command": command}) == "DENY"


def test_argv_shell_write_to_an_outside_path_is_denied() -> None:
    argv = ["pwsh", "-Command", f"Set-Content {_OUTSIDE} hi"]
    assert _verdict("shell", {"command": argv}) == "DENY"


@pytest.mark.parametrize(
    "command",
    [
        "echo hi > out.txt",
        "echo hi > sub\\out.txt",
        "Set-Content -Path sub\\out.txt -Value C:\\outside\\not-a-target",
        "Copy-Item C:\\outside\\in.txt .\\here.txt",
        "cp /tmp/in.txt here.txt",
        "git status 2> /dev/null",
        "dir > $null",
        "echo hi 2>&1",
        "ls -la",
    ],
)
def test_in_tree_and_sink_writes_are_allowed(command: str) -> None:
    assert _verdict("shell", {"command": command}) == "ALLOW"


@pytest.mark.parametrize(
    ("command", "targets"),
    [
        ("echo hi > a.txt 2> b.txt", ["a.txt", "b.txt"]),
        ("tee a b", ["a", "b"]),
        ("cp -r src dst", ["dst"]),
        ("Copy-Item -Path src -Destination dst -Force", ["dst"]),
        ("Set-Content -Path:a.txt -Value x", ["a.txt"]),
        ("echo hi > /dev/null", []),
    ],
)
def test_shell_write_targets(command: str, targets: list[str]) -> None:
    assert shell_write_targets(command) == targets
