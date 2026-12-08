"""The fork patch gives ``ShutdownSignalingServer.run`` the Windows shutdown listener."""

from __future__ import annotations

import uvicorn

from omnigent._fork import patches, windows_shutdown
from omnigent.server import graceful_shutdown


def _server() -> graceful_shutdown.ShutdownSignalingServer:
    return graceful_shutdown.ShutdownSignalingServer(uvicorn.Config(app=lambda *_: None))


def test_run_is_defined_on_the_class_after_install() -> None:
    patches.install()

    assert "run" in vars(graceful_shutdown.ShutdownSignalingServer)


def test_run_goes_through_run_server_on_windows(monkeypatch) -> None:
    patches.install()
    calls: list[object] = []

    def record(server, run):
        calls.append(server)
        return "drained"

    monkeypatch.setattr(windows_shutdown, "IS_WINDOWS", True)
    monkeypatch.setattr("omnigent.inner.windows_shutdown_cli.run_server", record)
    server = _server()

    assert server.run() == "drained"
    assert calls == [server]


def test_run_calls_uvicorn_directly_off_windows(monkeypatch) -> None:
    patches.install()
    seen: list[object] = []
    monkeypatch.setattr(windows_shutdown, "IS_WINDOWS", False)
    monkeypatch.setattr(
        "omnigent.inner.windows_shutdown_cli.run_server",
        lambda *_: (_ for _ in ()).throw(AssertionError("run_server must not be used")),
    )
    monkeypatch.setattr(uvicorn.Server, "run", lambda self, *a, **kw: seen.append((a, kw)) or "ok")

    assert _server().run(sockets=[]) == "ok"
    assert seen == [((), {"sockets": []})]
