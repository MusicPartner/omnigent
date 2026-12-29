"""Server-managed connections: validation, masking, scopes and the stored form."""

from __future__ import annotations

import httpx
import pytest

from omnigent.errors import ErrorCode
from omnigent.managed_connections import (
    STORE_PROVIDER,
    ManagedConnectionError,
    ManagedConnections,
    anthropic_base_url,
    anthropic_model_name,
    mask_secret,
)
from omnigent.project_connections import (
    ProjectConnectionError,
    managed_connection_id,
    parse_connection,
    require_applicable_connection,
    routed_family,
    with_connection,
)
from omnigent.stores.credential_store.local_cipher import LocalSecretCipher
from omnigent.stores.credential_store.sqlalchemy_store import CredentialStore

KEY = "sk-live-1234567890abcdef"
BODY = {"name": "Team A", "gateway_url": "https://gateway.example.com/", "api_key": KEY}


@pytest.fixture
def service(db_uri: str) -> ManagedConnections:
    return ManagedConnections(CredentialStore(db_uri, LocalSecretCipher(b"k" * 32)))


def test_saved_http_gateway_requires_repair_before_use(service: ManagedConnections) -> None:
    service._store.upsert(
        "owner",
        STORE_PROVIDER,
        account_id="legacy",
        secret={"api_key": KEY},
        metadata={"gateway_url": "http://gateway.example.com"},
    )
    with pytest.raises(ManagedConnectionError, match="Update the connection URL"):
        service.secrets("legacy", user_id="owner")
    service.update(
        "legacy",
        {"gateway_url": "http://127.0.0.1", "api_key": KEY},
        user_id="owner",
        is_admin=False,
    )
    assert service.secrets("legacy", user_id="owner") is not None


def test_mask_never_reveals_a_short_key() -> None:
    assert mask_secret(None) is None
    assert mask_secret("short-key") == "****"
    assert mask_secret(KEY) == "****cdef"


def test_create_returns_only_masked_keys(service: ManagedConnections) -> None:
    models = [{"id": "m1"}, {"id": "m2", "vision": True}, {"id": "m3", "vision": False}]
    created = service.create(
        {**BODY, "budget_key": "bk-0987654321fedcba", "route": "/v1/router/", "models": models},
        user_id="alice",
        allow_shared=False,
    )
    shown = created.to_response()
    assert shown["api_key"] == "****cdef" and shown["budget_key"] == "****dcba"
    assert KEY not in repr(shown) and "bk-0987" not in repr(shown)
    assert shown["gateway_url"] == "https://gateway.example.com"
    assert created.base_url == "https://gateway.example.com/v1/router"
    assert shown["models"] == models and shown["scope"] == "personal"
    stored = service.get(created.id, user_id="alice")
    assert stored is not None and stored.models == tuple(models)


@pytest.mark.parametrize(
    ("backend", "gateway_url", "route", "base_url"),
    [
        ("archestra", "https://gateway.example.com", "", "/v1/model-router"),
        (
            "archestra",
            "https://gateway.example.com",
            "/v1/model-router/agent-7",
            "/v1/model-router/agent-7",
        ),
        ("archestra", "https://gateway.example.com/v1/model-router", "", "/v1/model-router"),
        ("generic", "https://gateway.example.com", "", ""),
    ],
)
def test_an_empty_archestra_route_calls_the_model_router(
    service: ManagedConnections, backend: str, gateway_url: str, route: str, base_url: str
) -> None:
    created = service.create(
        {**BODY, "backend": backend, "gateway_url": gateway_url, "route": route},
        user_id="alice",
        allow_shared=False,
    )
    # The stored route stays as entered; discovery, tests and sessions use base_url.
    assert created.route == route
    assert created.base_url == "https://gateway.example.com" + base_url
    assert created.to_response()["base_url"] == created.base_url


def test_discovery_on_an_empty_archestra_route_lists_the_model_router(
    service: ManagedConnections,
) -> None:
    from omnigent.gateway_discovery import gateway_policy_from_config

    paths: list[str] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/api/llm-models/available":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "gpt-6-luna",
                        "provider": "openai",
                        "capabilities": {"inputModalities": ["text", "image"]},
                    },
                    {
                        "id": "gpt-6-astra",
                        "provider": "openai",
                        "capabilities": {"inputModalities": ["text"]},
                    },
                ],
            )
        return httpx.Response(
            200,
            json={"data": [{"id": f"openai:gpt-6-{name}"} for name in ("luna", "astra", "nova")]},
        )

    service.gateway_policy = gateway_policy_from_config(
        {"managed_connections": {"allowed_gateway_origins": ["https://gateway.example.com"]}}
    )
    service.gateway_transport = httpx.MockTransport(gateway)
    created = service.create(
        {**BODY, "backend": "archestra", "budget_key": "reporting-key", "harnesses": ["copilot"]},
        user_id="alice",
        allow_shared=False,
    )
    found = service.discover(created.id, user_id="alice")
    assert found is not None
    assert {m["id"]: m["vision"] for m in found["models"]} == {
        "openai:gpt-6-luna": True,
        "openai:gpt-6-astra": False,
        "openai:gpt-6-nova": None,
    }
    assert paths == ["/v1/model-router/models", "/api/llm-models/available"]
    service.fill_auto_models(created.id, user_id="alice")
    stored = service.get(created.id, user_id="alice")
    assert stored is not None
    assert {m["id"]: m["vision"] for m in stored.models if "vision" in m} == {
        "openai:gpt-6-luna": True,
        "openai:gpt-6-astra": False,
    }


def test_secret_is_encrypted_at_rest_and_readable_through_secrets(
    service: ManagedConnections, db_uri: str
) -> None:
    created = service.create(BODY, user_id="alice", allow_shared=False)
    from sqlalchemy import text

    from omnigent.db.utils import get_or_create_engine

    with get_or_create_engine(db_uri).connect() as conn:
        stored = conn.execute(text("SELECT secret_enc, metadata_json FROM connections")).one()
    assert KEY not in stored[0] and KEY not in stored[1]
    secrets = service.secrets(created.id, user_id="alice")
    assert secrets is not None and secrets.api_key == KEY and secrets.budget_key is None
    assert KEY not in repr(secrets)
    assert service.secrets(created.id, user_id="bob") is None


def test_personal_connections_are_private_and_shared_ones_visible(
    service: ManagedConnections,
) -> None:
    mine = service.create(BODY, user_id="alice", allow_shared=False)
    shared = service.create(
        {**BODY, "name": "Team", "shared": True}, user_id="root", allow_shared=True
    )
    assert [c.id for c in service.list(user_id="alice")] == sorted(
        [mine.id, shared.id], key=lambda i: {mine.id: "Team A", shared.id: "Team"}[i].lower()
    )
    assert [c.id for c in service.list(user_id="bob")] == [shared.id]
    assert service.get(mine.id, user_id="bob") is None
    assert service.get(shared.id, user_id="bob") is not None
    assert service.secrets(shared.id, user_id="bob").api_key == KEY


def test_only_admins_create_or_change_shared(service: ManagedConnections) -> None:
    with pytest.raises(ManagedConnectionError) as refused:
        service.create({**BODY, "shared": True}, user_id="alice", allow_shared=False)
    assert refused.value.code == ErrorCode.FORBIDDEN
    shared = service.create({**BODY, "shared": True}, user_id="root", allow_shared=True)
    with pytest.raises(ManagedConnectionError, match="administrators"):
        service.update(shared.id, {"name": "x"}, user_id="alice", is_admin=False)
    with pytest.raises(ManagedConnectionError, match="administrators"):
        service.delete(shared.id, user_id="alice", is_admin=False)
    assert service.update(shared.id, {"name": "x"}, user_id="root", is_admin=True).name == "x"
    assert service.delete(shared.id, user_id="root", is_admin=True)
    assert service.get(shared.id, user_id="alice") is None


def test_update_keeps_omitted_keys_and_clears_budget_key(service: ManagedConnections) -> None:
    created = service.create(
        {**BODY, "budget_key": "bk-0987654321fedcba"}, user_id="a", allow_shared=False
    )
    renamed = service.update(created.id, {"name": "Renamed"}, user_id="a", is_admin=False)
    assert renamed.name == "Renamed" and renamed.api_key_masked == "****cdef"
    assert renamed.budget_key_masked == "****dcba"
    rotated = service.update(
        created.id,
        {"api_key": "sk-new-0000000000zzzz", "budget_key": None},
        user_id="a",
        is_admin=False,
    )
    assert rotated.api_key_masked == "****zzzz" and rotated.budget_key_masked is None
    assert service.secrets(created.id, user_id="a").api_key == "sk-new-0000000000zzzz"
    assert service.update("0" * 32, {"name": "x"}, user_id="a", is_admin=False) is None
    with pytest.raises(ManagedConnectionError, match="scope"):
        service.update(created.id, {"shared": True}, user_id="a", is_admin=True)


def test_litellm_takes_no_new_reporting_key_and_keeps_a_stored_one(
    service: ManagedConnections,
) -> None:
    with pytest.raises(ManagedConnectionError, match="no reporting API key"):
        service.create(
            {**BODY, "backend": "litellm", "budget_key": "bk-0987654321fedcba"},
            user_id="a",
            allow_shared=False,
        )
    service._store.upsert(
        "a",
        STORE_PROVIDER,
        account_id="stored",
        secret={"api_key": KEY, "budget_key": "bk-0987654321fedcba"},
        metadata={"gateway_url": "https://gateway.example.com", "backend": "litellm"},
    )

    def edit(patch: dict[str, object]) -> str | None:
        updated = service.update("stored", patch, user_id="a", is_admin=False)
        assert updated is not None
        return updated.budget_key_masked

    assert edit({"name": "Renamed"}) == "****dcba"
    with pytest.raises(ManagedConnectionError, match="no reporting API key"):
        edit({"budget_key": "bk-new-0000000000"})
    assert edit({"budget_key": None}) is None


def test_moving_to_another_gateway_needs_its_key(service: ManagedConnections) -> None:
    created = service.create(
        {**BODY, "budget_key": "bk-0987654321fedcba"}, user_id="a", allow_shared=False
    )
    # The same origin (case, default port, path) keeps the stored keys.
    same = service.update(
        created.id,
        {"gateway_url": "https://GATEWAY.example.com:443/v2"},
        user_id="a",
        is_admin=False,
    )
    assert same.api_key_masked == "****cdef" and same.budget_key_masked == "****dcba"
    for other in (
        "https://other.example.com",
        "http://127.0.0.1",
        "https://gateway.example.com:8443",
    ):
        with pytest.raises(ManagedConnectionError, match="API key"):
            service.update(created.id, {"gateway_url": other}, user_id="a", is_admin=False)
    assert service.secrets(created.id, user_id="a").api_key == KEY
    moved = service.update(
        created.id,
        {"gateway_url": "https://other.example.com", "api_key": "sk-other-000000000yyyy"},
        user_id="a",
        is_admin=False,
    )
    # The old gateway's budget key does not follow the connection to the new one.
    assert moved.api_key_masked == "****yyyy" and moved.budget_key_masked is None


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"gateway_url": "ftp://x"}, "http"),
        ({"gateway_url": "https://user:pw@gateway.example.com"}, "credentials"),
        ({"gateway_url": "https://gateway.example.com?k=1"}, "query"),
        ({"api_key": "has space"}, "single-line"),
        ({"api_key": ""}, "single-line"),
        ({"backend": "other"}, "backend"),
        ({"route": "no-slash"}, "route"),
        ({"route": "/a?b"}, "route"),
        ({"harnesses": ["pi"]}, "harnesses"),
        ({"models": [{"id": "ok", "extra": 1}]}, "Unknown model field"),
        ({"models": [{"id": "ok", "vision": "true"}]}, "vision must be true or false"),
        ({"models": [{"id": "a", "default": True}, {"id": "b", "default": True}]}, "default"),
        ({"models": [{"id": "bad id"}]}, "model needs an id"),
        ({"unknown": 1}, "Unknown connection field"),
    ],
)
def test_invalid_input_is_refused_without_echoing_the_key(
    service: ManagedConnections, patch: dict[str, object], message: str
) -> None:
    with pytest.raises(ManagedConnectionError, match=message) as refused:
        service.create({**BODY, **patch}, user_id="a", allow_shared=False)
    assert KEY not in str(refused.value)


def test_missing_key_is_refused(service: ManagedConnections) -> None:
    with pytest.raises(ManagedConnectionError, match="api_key"):
        service.create(
            {"name": "n", "gateway_url": "https://gateway.example.com"},
            user_id="a",
            allow_shared=False,
        )


def test_single_user_mode_uses_the_local_owner(service: ManagedConnections) -> None:
    created = service.create(BODY, user_id=None, allow_shared=True)
    assert service.get(created.id, user_id=None) is not None
    assert created.owner == "local"


def test_a_session_binding_needs_both_stores(service: ManagedConnections) -> None:
    assert service.session_binding("a" * 32, session_id="s", host_id="h", user_id="alice") is None


CID = "c" * 32


def test_project_binding_stores_the_reference_only() -> None:
    config = with_connection({}, "claude", {"source": "managed", "connection_id": CID})
    assert config["connections"]["claude"] == {
        "source": "managed",
        "enforce": True,
        # A managed session also gets its own config directory, without the user's sign-in.
        "isolate_config": True,
        "connection_id": CID,
    }
    assert managed_connection_id(config, "claude") == CID
    assert managed_connection_id(config, "codex") is None
    connection = parse_connection("codex", {"source": "managed", "connection_id": CID})
    assert connection.managed


@pytest.mark.parametrize(
    "raw",
    [
        {"source": "managed"},
        {"source": "managed", "connection_id": "not-an-id"},
        {"source": "managed", "connection_id": CID, "codex_profile": "p"},
        {"source": "managed", "connection_id": CID, "api_key": "sk"},
        {"source": "harness-native", "connection_id": CID, "codex_profile": "p"},
    ],
)
def test_bad_managed_bindings_are_refused(raw: dict[str, object]) -> None:
    with pytest.raises(ProjectConnectionError):
        parse_connection("codex", raw)


def test_managed_binding_routes_native_and_sdk_sessions() -> None:
    config = with_connection({}, "codex", {"source": "managed", "connection_id": CID})
    require_applicable_connection(
        project_config=config, harness="codex-native", executor_auth=None, launch_args=["--x"]
    )
    assert (
        routed_family(project_config=config, harness="codex-native", executor_auth=None) == "codex"
    )
    assert (
        routed_family(project_config=config, harness="claude-native", executor_auth=None) is None
    )
    # The Codex SDK harness takes the managed connection through its environment.
    require_applicable_connection(
        project_config=config, harness="codex", executor_auth=None, launch_args=["--x"]
    )
    assert routed_family(project_config=config, harness="codex", executor_auth=None) == "codex"


PROFILE = "0b0c6b3a-1d2e-4f50-8a9b-123456789abc"


@pytest.mark.parametrize(
    ("backend", "gateway_url", "route", "expected"),
    [
        ("archestra", "https://gw.example.com", "", "https://gw.example.com/v1/anthropic"),
        (
            "archestra",
            "https://gw.example.com/v1/model-router",
            "",
            "https://gw.example.com/v1/anthropic",
        ),
        (
            "archestra",
            "https://gw.example.com",
            f"/v1/model-router/{PROFILE}",
            f"https://gw.example.com/v1/anthropic/{PROFILE}",
        ),
        # A router agent id that is not a profile UUID has no proxy counterpart.
        (
            "archestra",
            "https://gw.example.com",
            "/v1/model-router/agent-7",
            "https://gw.example.com/v1/anthropic",
        ),
        (
            "archestra",
            f"https://gw.example.com/v1/model-router/{PROFILE}",
            "",
            f"https://gw.example.com/v1/anthropic/{PROFILE}",
        ),
        ("litellm", "https://gw.example.com", "/proxy", "https://gw.example.com/proxy"),
        ("litellm", "https://gw.example.com", "", "https://gw.example.com"),
        ("litellm", "https://gw.example.com/v1/", "/v1", "https://gw.example.com"),
        ("generic", "https://gw.example.com", "/v1/router", "https://gw.example.com"),
    ],
)
def test_anthropic_base_url_per_backend(
    backend: str, gateway_url: str, route: str, expected: str
) -> None:
    assert anthropic_base_url(backend, gateway_url, route) == expected


@pytest.mark.parametrize(
    ("backend", "model_id", "expected"),
    [
        ("archestra", "anthropic:claude-haiku-5-5", "claude-haiku-5-5"),
        ("archestra", "claude-haiku-5-5", "claude-haiku-5-5"),
        ("litellm", "team/claude-haiku-5-5", "team/claude-haiku-5-5"),
        ("generic", "claude-haiku-5-5", "claude-haiku-5-5"),
    ],
)
def test_anthropic_model_name_per_backend(backend: str, model_id: str, expected: str) -> None:
    assert anthropic_model_name(backend, model_id) == expected
