"""The server app takes each feature's part from its topic, in one fixed order."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import server_app
from omnigent._fork.server_app import AppStores, ForkServer, ServerPart, register_server_part


def test_registered_parts_mount_in_the_order_the_app_relies_on() -> None:
    assert [part.id for part in server_app._ordered_parts()] == [
        "local runner transport",
        "connection state",
        "central settings",
        "project connections",
        "host agents",
        "managed connections",
    ]


async def test_each_step_runs_the_parts_that_take_part_in_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server_app, "_parts", {})
    calls: list[tuple[Any, ...]] = []

    async def seed(connection: Any) -> None:
        calls.append(("seed", connection))

    register_server_part(
        ServerPart(
            "late",
            2,
            install=lambda server, app, stores: calls.append(("late", app, stores)),
            host_connected=lambda server, connection: calls.append(("connected", connection)),
        )
    )
    register_server_part(
        ServerPart(
            "early",
            1,
            build_settings=lambda config, flags, accounts, schema: config["value"],
            install=lambda server, app, stores: calls.append(("early", server.central_settings)),
            add_frontend_features=lambda server, features: features.update(early=True),
            seed_host_agents=seed,
            override_runner_ws_factory=lambda router: calls.append(("factory", router)),
        )
    )
    flags = SimpleNamespace(enabled=lambda _feature: False)
    server = server_app.prepare({"value": "settings"}, flags, None, {})  # type: ignore[arg-type]
    app = SimpleNamespace(
        state=SimpleNamespace(
            mcp_registry_auth="auth",
            host_registry="registry",
            host_store="hosts",
            runner_router="runners",
        )
    )
    server.install(app, "projects", "sessions", "connections")  # type: ignore[arg-type]
    server.override_runner_ws_factory("router")  # type: ignore[arg-type]
    await server.seed_host_agents(None)
    server.host_connected(None)
    server.host_connected("host")
    assert calls == [
        ("early", "settings"),
        (
            "late",
            app,
            AppStores(
                project_store="projects",  # type: ignore[arg-type]
                conversation_store="sessions",  # type: ignore[arg-type]
                auth_provider="auth",  # type: ignore[arg-type]
                host_registry="registry",  # type: ignore[arg-type]
                host_store="hosts",  # type: ignore[arg-type]
                managed_connections="connections",
                runner_router="runners",  # type: ignore[arg-type]
            ),
        ),
        ("factory", "router"),
        ("seed", None),
        ("connected", "host"),
    ]
    features: dict[str, bool] = {}
    server.add_frontend_features(features, flags)  # type: ignore[arg-type]
    assert features["early"] is True


def test_a_server_without_the_settings_feature_still_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server_app, "_parts", {})
    flags = SimpleNamespace(enabled=lambda _feature: False)
    server = server_app.prepare({}, flags, None, {})  # type: ignore[arg-type]
    assert isinstance(server, ForkServer)
    assert server.central_settings is None
