"""Fork tests: the install route answers for the Copilot SDK and Copilot CLI.

Reuses the install fixtures of ``test_hosts_install_harness.py`` (a mock host
answers each ``host.install_harness`` frame), so the route, allowlist and
ownership checks are the production ones.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from omnigent import _platform
from tests.server.integration.test_hosts_install_harness import (  # noqa: F401
    _HOST_ID,
    _enable_install_flag,
    install_app,
    install_setup,
)

pytestmark = pytest.mark.asyncio


async def test_install_route_accepts_the_copilot_sdk(
    install_setup: tuple,  # noqa: F811
) -> None:
    """The Copilot SDK is on the allowlist on every platform and installs."""
    app, _reg, _comm, _replies, _drain = install_setup
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(f"/v1/hosts/{_HOST_ID}/harnesses/copilot/install")

    assert resp.status_code == 200
    assert resp.json()["configured_harnesses"]["copilot"] is True


@pytest.mark.parametrize("server_on_windows", [True, False], ids=["windows", "linux"])
async def test_install_route_forwards_the_copilot_cli_from_any_server_platform(
    install_setup: tuple,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    server_on_windows: bool,
) -> None:
    """A Linux server forwards the Copilot CLI install; the host decides if it can run it."""
    monkeypatch.setattr(_platform, "IS_WINDOWS", server_on_windows)
    app, _reg, _comm, _replies, _drain = install_setup
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(f"/v1/hosts/{_HOST_ID}/harnesses/acp:copilot-cli/install")

    assert resp.status_code == 200
    assert resp.json()["configured_harnesses"]["acp:copilot-cli"] is True


@pytest.mark.parametrize("server_on_windows", [True, False], ids=["windows", "linux"])
@pytest.mark.parametrize("harness", ["acp:copilot-cli", "copilot-native"])
async def test_native_copilot_and_the_cli_agent_join_one_running_install(
    install_setup: tuple,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
    server_on_windows: bool,
) -> None:
    """Two installs of one CLI must not run together, whatever card started the first."""
    monkeypatch.setattr(_platform, "IS_WINDOWS", server_on_windows)
    app, registry, _comm, _replies, _drain = install_setup

    async def running_install() -> dict[str, Any]:
        return {"status": "ok", "version": "from the running install"}

    conn = registry.get(_HOST_ID)
    conn.inflight_installs["acp:copilot-cli"] = asyncio.create_task(running_install())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(f"/v1/hosts/{_HOST_ID}/harnesses/{harness}/install")

    assert resp.status_code == 200
    assert resp.json()["version"] == "from the running install"
