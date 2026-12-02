"""Terminal-env wrapper hands upstream the real app-server on every platform."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from omnigent.harnesses.codex_native import windows_app_server


class _Server:
    def __init__(self) -> None:
        self.env = {"PATH": "C:\bin", "OPENAI_API_KEY": "k"}
        self.codex_home = "home"
        self.extra = "kept"


def test_non_windows_calls_upstream_with_the_original_server() -> None:
    seen: list[Any] = []

    def original(server: Any) -> dict[str, str]:
        seen.append(server)
        return {"A": "1"}

    module = SimpleNamespace(IS_WINDOWS=False)
    wrapped = windows_app_server._wrap_terminal_env(module, original)
    server = _Server()
    assert wrapped(server) == {"A": "1"}
    assert seen == [server]


def test_windows_passes_a_copy_that_keeps_other_attributes(monkeypatch: Any) -> None:
    seen: list[Any] = []

    def original(server: Any) -> dict[str, str]:
        seen.append(server)
        return {}

    monkeypatch.setattr(
        windows_app_server, "prepare_native_powershell_env", lambda env, **_: {**env, "Path": "p"}
    )
    module = SimpleNamespace(IS_WINDOWS=True)
    server = _Server()
    result = windows_app_server._wrap_terminal_env(module, original)(server)
    (clone,) = seen
    assert clone is not server
    assert isinstance(clone, _Server)
    assert clone.extra == "kept"
    assert clone.env["Path"] == "p"
    assert "Path" not in server.env
    assert result["Path"] == "p"
