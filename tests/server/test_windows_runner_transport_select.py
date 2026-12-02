"""Local runner transport selection wiring for server startup."""

from __future__ import annotations

from types import SimpleNamespace

from omnigent.server import windows_runner_transport as wrt


def test_select_without_env_leaves_router_untouched(monkeypatch) -> None:
    monkeypatch.delenv(wrt.RUNNER_TCP_BASE_URL_ENV, raising=False)
    monkeypatch.delenv(wrt.RUNNER_UDS_PATH_ENV, raising=False)
    router = SimpleNamespace(_transport_locator=None)
    wrt.select_local_runner_transport(router)
    assert router._transport_locator is None
    assert router._local_runner_ws_factory is None


def test_select_with_tcp_env_sets_locator_and_factory(monkeypatch) -> None:
    monkeypatch.setenv(wrt.RUNNER_TCP_BASE_URL_ENV, "http://127.0.0.1:9876")
    router = SimpleNamespace(_transport_locator=None)
    wrt.select_local_runner_transport(router)
    assert router._transport_locator is not None
    assert callable(router._local_runner_ws_factory)


def test_override_installs_factory_and_clears_resolver(monkeypatch) -> None:
    import omnigent.runtime as runtime

    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(runtime, "set_runner_ws_factory", lambda f: calls.append(("ws", f)))
    monkeypatch.setattr(
        runtime, "set_runner_direct_attach_resolver", lambda r: calls.append(("res", r))
    )
    factory = object()
    wrt.override_runner_ws_factory(SimpleNamespace(_local_runner_ws_factory=factory))
    assert calls == [("ws", factory), ("res", None)]


def test_override_noop_without_local_factory(monkeypatch) -> None:
    import omnigent.runtime as runtime

    calls: list[object] = []
    monkeypatch.setattr(runtime, "set_runner_ws_factory", calls.append)
    wrt.override_runner_ws_factory(SimpleNamespace(_local_runner_ws_factory=None))
    assert calls == []
