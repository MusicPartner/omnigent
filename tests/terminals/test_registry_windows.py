"""The registry routes terminal creation through its configured mux backend."""

from __future__ import annotations

import contextlib
from pathlib import Path

from omnigent.inner.datamodel import TerminalEnvSpec
from omnigent.inner.terminal import TerminalInstance
from omnigent.terminals import registry as registry_module
from omnigent.terminals.registry import TerminalRegistry


class _Backend:
    name = "fake"

    def __init__(self, instance: TerminalInstance, cwd: Path) -> None:
        self.instance = instance
        self.cwd = cwd
        self.calls: list[dict[str, object]] = []

    def create(self, *args: object, **kwargs: object) -> tuple[TerminalInstance, Path]:
        self.calls.append({"args": args, **kwargs})
        return self.instance, self.cwd


async def test_launch_uses_registry_backend(tmp_path: Path) -> None:
    instance = TerminalInstance("shell", "s1", tmp_path / "sock", tmp_path)
    backend = _Backend(instance, tmp_path)
    reg = TerminalRegistry(backend=backend)  # type: ignore[arg-type]
    assert reg._backend is backend  # type: ignore[attr-defined]
    # The unlaunched fake instance cannot start; creation routing is the subject.
    with contextlib.suppress(Exception):
        await reg.launch("conv", "shell", "s1", TerminalEnvSpec(command="sh"))
    assert backend.calls
    assert backend.calls[0]["args"][:2] == ("shell", "s1")  # type: ignore[index]
    assert "parent_os_env" in backend.calls[0]


def test_default_backend_is_selected_without_override() -> None:
    reg = TerminalRegistry()
    assert reg._backend.name in {"tmux", "psmux"}  # type: ignore[attr-defined]
    assert registry_module.create_terminal_instance.__name__ == "create_terminal_instance"
