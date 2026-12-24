"""Local runner transport selection wiring for server startup."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from omnigent.runtime import _globals, get_runner_router, get_runner_ws_factory
from omnigent.runtime.agent_cache import AgentCache
from omnigent.server import windows_runner_transport as wrt
from omnigent.server.app import create_app
from omnigent.stores.agent_store.sqlalchemy_store import SqlAlchemyAgentStore
from omnigent.stores.artifact_store.local import LocalArtifactStore
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.file_store.sqlalchemy_store import SqlAlchemyFileStore


def test_create_app_routes_runners_over_the_configured_transport(
    runtime_init: None,
    db_uri: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv(wrt.RUNNER_TCP_BASE_URL_ENV, "http://127.0.0.1:9876")
    # create_app and its startup set these process globals; restore them afterwards.
    caplog.set_level(logging.INFO, logger="omnigent")
    monkeypatch.setattr(_globals, "_runner_router", None)
    monkeypatch.setattr(_globals, "_runner_ws_factory", None)
    artifact_store = LocalArtifactStore(str(tmp_path / "artifacts"))
    app = create_app(
        agent_store=SqlAlchemyAgentStore(db_uri),
        file_store=SqlAlchemyFileStore(db_uri),
        conversation_store=SqlAlchemyConversationStore(db_uri),
        artifact_store=artifact_store,
        agent_cache=AgentCache(artifact_store=artifact_store, cache_dir=tmp_path / "cache"),
    )

    with TestClient(app):
        router = get_runner_router()
        client = router._client_for_runner("runner_a")
        assert str(client.base_url) == "http://127.0.0.1:9876"
        assert get_runner_ws_factory() is router._local_runner_ws_factory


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
