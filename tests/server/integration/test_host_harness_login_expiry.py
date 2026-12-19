"""Device login ends at the earlier of the server and host deadlines."""

import pytest
from httpx import ASGITransport, AsyncClient

from omnigent.host.frames import HARNESS_LOGIN_TIMEOUT_S
from omnigent.server.routes import hosts
from tests.server.integration import test_hosts_install_harness as harness

_enable_install_flag = harness._enable_install_flag
install_app = harness.install_app
install_setup = harness.install_setup
_HOST_ID = harness._HOST_ID


@pytest.mark.asyncio
@pytest.mark.parametrize("host_timeout", [60, 900])
async def test_host_login_expiry(install_setup, monkeypatch, host_timeout: int) -> None:
    app, registry, _, replies, _ = install_setup
    now = 1_800_000_000
    monkeypatch.setattr(hosts, "now_epoch", lambda: now)
    deadline = now + min(host_timeout, int(HARNESS_LOGIN_TIMEOUT_S))
    replies["__login__"] = {"expires_at": now + host_timeout}
    replies["__cancel__"] = {"completion": {"success": True}}
    path = f"/v1/hosts/{_HOST_ID}/harnesses/codex/login"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        started = (await client.post(path)).json()
        login_id = started["login_id"]
        conn = registry.get(_HOST_ID)
        assert conn is not None
        assert started["expires_at"] == conn.harness_logins[login_id].expires_at == deadline

        now = deadline - 1
        assert (await client.get(f"{path}/{login_id}")).json()["status"] == "pending"
        now = deadline
        status = await client.get(f"{path}/{login_id}")
        assert replies["__cancelled__"] == {login_id: True}
        assert status.json() == {"status": "expired", "expired": True, "error": "login expired"}
