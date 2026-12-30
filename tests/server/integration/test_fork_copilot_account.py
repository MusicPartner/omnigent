"""The routes that sign Codex in and out, and store a key, take GitHub Copilot in every form."""

import functools

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from omnigent._fork.copilot_account import CAP_COPILOT_LOGIN
from omnigent.host.frames import HostHarnessLogoutResultFrame
from omnigent.server.auth import AuthProvider, UnifiedAuthProvider
from omnigent.server.feature_flags import FeatureFlags
from omnigent.server.host_registry import HostRegistry
from omnigent.server.routes.hosts import create_hosts_router
from tests.server.integration import test_hosts_install_harness as install
from tests.server.integration import test_hosts_store_credential as credential

_enable_install_flag = install._enable_install_flag
install_app = install.install_app
install_setup = install.install_setup
cred_app = credential.cred_app
cred_setup = credential.cred_setup

pytestmark = pytest.mark.asyncio
every_form = pytest.mark.parametrize("harness", ["copilot", "copilot-native", "acp:copilot-cli"])
_GITHUB = {"verification_url": "https://github.com/login/device"}
_CALLS = (
    ("POST", "login"),
    ("GET", "login/login-1"),
    ("DELETE", "login/login-1"),
    ("POST", "logout"),
    ("POST", "credential"),
)
_TOKEN = {"kind": "key", "secret": "github_pat_example"}


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _path(harness: str) -> str:
    return f"/v1/hosts/{install._HOST_ID}/harnesses/{harness}"


@pytest.fixture
def copilot_host(install_setup):
    """The mock host in the version that signs Copilot in."""
    install_setup[1].get(install._HOST_ID).hello.capabilities.append(CAP_COPILOT_LOGIN)
    return install_setup


@pytest.mark.parametrize(
    "harness", ["copilot", "copilot-native", "acp:copilot-cli", "acp:copilot-cli--review"]
)
async def test_copilot_signs_in_with_a_code_and_out(copilot_host, harness: str) -> None:
    app, _registry, _comm, replies, _task = copilot_host
    replies["__login__"] = _GITHUB
    path = _path(harness)
    async with _client(app) as client:
        started = await client.post(f"{path}/login")
        assert started.status_code == 200, started.text
        assert started.json()["user_code"] == "ABCD-EFGH"
        login_id = started.json()["login_id"]
        # Another form of Copilot shares the sign-in, so it meets the one that runs.
        busy = await client.post(f"{_path('copilot')}/login")
        assert busy.status_code == 409
        status = await client.get(f"{path}/login/{login_id}")
        assert status.json()["status"] == "pending"
        for later in (busy, status):
            assert "ABCD-EFGH" not in later.text
        assert (await client.delete(f"{path}/login/{login_id}")).status_code == 200
        assert replies["__cancelled__"] == {login_id: True}

        ended = await client.post(f"{path}/logout")
        assert ended.status_code == 200, ended.text
        assert "note" not in ended.json()


async def test_a_sign_out_tells_what_stays_signed_in(copilot_host, monkeypatch) -> None:
    note = "Still signed in: the GitHub CLI."
    answer = functools.partial(HostHarnessLogoutResultFrame, error=note)
    monkeypatch.setattr(install, "HostHarnessLogoutResultFrame", answer)
    async with _client(copilot_host[0]) as client:
        ended = await client.post(f"{_path('copilot')}/logout")
    assert ended.status_code == 200, ended.text
    assert ended.json()["note"] == note


@every_form
async def test_an_older_host_is_asked_to_update(install_setup, harness: str) -> None:
    app, _registry, _comm, replies, _task = install_setup
    async with _client(app) as client:
        for call in ("login", "logout", "credential"):
            body = _TOKEN if call == "credential" else None
            refused = await client.post(f"{_path(harness)}/{call}", json=body)
            assert refused.status_code == 501, (call, refused.text)
            assert "Update Omnigent on this machine" in refused.text
            assert _TOKEN["secret"] not in refused.text
    # Nothing was sent to the host.
    assert "__started__" not in replies
    assert "__logout_harnesses__" not in replies


@pytest.mark.parametrize("harness", ["copilot", "codex"])
async def test_a_program_with_a_token_starts_no_sign_in(
    install_app, monkeypatch, harness: str
) -> None:
    _app, _registry, host_store, conv_store = install_app
    monkeypatch.setattr(UnifiedAuthProvider, "session_cookie_name", property(lambda _: "ap_test"))
    provider = UnifiedAuthProvider(source="header", local_single_user=False)
    app = FastAPI()
    router = create_hosts_router(HostRegistry(), host_store, conv_store, auth_provider=provider)
    app.include_router(router, prefix="/v1")
    headers = {"Authorization": "Bearer runner-token"}
    async with _client(app) as client:
        for call in ("login", "logout"):
            refused = await client.post(f"{_path(harness)}/{call}", headers=headers)
            assert refused.status_code == 403, (call, refused.text)
            assert "by the user in the web UI" in refused.text


async def test_a_sign_in_that_nobody_finishes_expires(copilot_host) -> None:
    app, registry, _comm, replies, _task = copilot_host
    replies["__login__"] = _GITHUB
    path = _path("copilot-native")
    async with _client(app) as client:
        login_id = (await client.post(f"{path}/login")).json()["login_id"]
        registry.get(install._HOST_ID).harness_logins[login_id].expires_at = 0
        status = await client.get(f"{path}/login/{login_id}")
    assert status.json()["status"] == "expired"
    assert replies["__cancelled__"] == {login_id: True}


async def test_a_sign_in_link_that_is_not_githubs_is_refused(copilot_host) -> None:
    app, _registry, _comm, replies, _task = copilot_host
    replies["__login__"] = {"verification_url": "https://auth.openai.com/codex/device"}
    async with _client(app) as client:
        refused = await client.post(f"{_path('copilot')}/login")
    assert refused.status_code == 502
    assert "openai.com" not in refused.text


class _HeaderAuth(AuthProvider):
    def get_user_id(self, request) -> str | None:
        return request.headers.get("X-Test-User")


@every_form
@pytest.mark.parametrize(("allowed", "code"), [(True, 403), (False, 404)], ids=["other", "off"])
async def test_only_the_owner_and_only_with_the_feature(
    install_app, harness: str, allowed: bool, code: int
) -> None:
    _app, _registry, host_store, conv_store = install_app
    host_store.upsert_on_connect(
        host_id=install._HOST_ID, name=install._HOST_NAME, user_id="alice@example.com"
    )
    # Without flags of its own the router reads the ones that the fixture switched on.
    options = {} if allowed else {"feature_flags": FeatureFlags()}
    app = FastAPI()
    app.include_router(
        create_hosts_router(
            HostRegistry(), host_store, conv_store, auth_provider=_HeaderAuth(), **options
        ),
        prefix="/v1",
    )
    user = "bob@example.com" if allowed else "alice@example.com"
    async with _client(app) as client:
        for method, call in _CALLS:
            refused = await client.request(
                method,
                f"{_path(harness)}/{call}",
                headers={"X-Test-User": user},
                json=_TOKEN if call == "credential" else None,
            )
            assert refused.status_code == code, (method, call, refused.text)


@every_form
async def test_a_github_token_goes_to_the_host(cred_setup, monkeypatch, harness: str) -> None:
    monkeypatch.setenv("OMNIGENT_FEATURES", "harness_install")
    app, registry, received, _replies = cred_setup
    registry.get(credential._HOST_ID).hello.capabilities.append(CAP_COPILOT_LOGIN)
    async with _client(app) as client:
        stored = await client.post(
            f"/v1/hosts/{credential._HOST_ID}/harnesses/{harness}/credential", json=_TOKEN
        )
    assert stored.status_code == 200, stored.text
    assert _TOKEN["secret"] not in stored.text
    assert [(frame.harness, frame.secret_value) for frame in received] == [
        (harness, _TOKEN["secret"])
    ]
