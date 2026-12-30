"""Fork-owned tests: the Copilot account model list for the launch picker."""

from __future__ import annotations

import asyncio
import sys
import types
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import SimpleNamespace

import pytest

import omnigent.onboarding.copilot_auth as copilot_auth
from omnigent.host.connect import HostModelOptionsFrame
from omnigent.inner import copilot_models
from omnigent.onboarding import copilot_cli_login, copilot_sdk_distribution
from tests.host.test_connect import _cleanup_host, _make_host_process


class _FakeClient:
    instances: list[_FakeClient] = []
    models: list[object] = []
    hang = False
    fail = False

    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs
        self.stopped = False
        _FakeClient.instances.append(self)

    async def start(self) -> None:
        if _FakeClient.fail:
            raise RuntimeError("not authenticated")

    async def list_models(self) -> list[object]:
        if _FakeClient.hang:
            await asyncio.sleep(60)
        return list(_FakeClient.models)

    async def stop(self) -> None:
        self.stopped = True


def _installed(monkeypatch: pytest.MonkeyPatch, **versions: str) -> None:
    """Let only the SDK packages *versions* be installed, by name with ``_`` for ``-``."""
    monkeypatch.setattr(
        copilot_sdk_distribution, "dist_version", lambda name: versions.get(name.replace("-", "_"))
    )


@pytest.fixture(autouse=True)
def _fake_sdk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _FakeClient.instances = []
    _FakeClient.models = [
        SimpleNamespace(id="gpt-5-mini", name="GPT-5 mini"),
        SimpleNamespace(id="claude-sonnet-4.5", name=""),
    ]
    _FakeClient.hang = False
    _FakeClient.fail = False
    module = types.ModuleType("copilot")
    module.__spec__ = ModuleSpec("copilot", None)
    module.CopilotClient = _FakeClient  # type: ignore[attr-defined]
    module.RuntimeConnection = SimpleNamespace(  # type: ignore[attr-defined]
        for_spawned_stdio=lambda **options: options
    )
    monkeypatch.setitem(sys.modules, "copilot", module)
    _installed(monkeypatch, microsoft_copilot_sdk="2.0.0")
    monkeypatch.setattr(copilot_models, "_recent_failures", {})
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))
    for var in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "COPILOT_GH_HOST"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(copilot_auth, "gh_cli_github_token", lambda host=None: None)
    monkeypatch.setattr(copilot_auth, "resolve_copilot_github_token", lambda config=None: None)
    monkeypatch.setattr(copilot_auth, "copilot_github_host", lambda config=None: None)


async def _listed_rows() -> list[dict[str, object]] | None:
    rows, _reason = await copilot_models.copilot_model_listing()
    return rows


async def test_rows_are_mapped_and_client_stopped() -> None:
    rows = await _listed_rows()
    assert rows == [
        {"id": "gpt-5-mini", "model": "gpt-5-mini", "displayName": "GPT-5 mini"},
        {
            "id": "claude-sonnet-4.5",
            "model": "claude-sonnet-4.5",
            "displayName": "claude-sonnet-4.5",
        },
    ]
    assert [client.stopped for client in _FakeClient.instances] == [True]


async def test_second_call_is_served_from_the_catalog() -> None:
    await _listed_rows()
    await _listed_rows()
    assert len(_FakeClient.instances) == 1


async def test_failure_and_timeout_return_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeClient.fail = True
    assert await _listed_rows() is None
    copilot_models._recent_failures.clear()
    _FakeClient.fail = False
    _FakeClient.hang = True
    monkeypatch.setattr(copilot_models, "LIST_MODELS_TIMEOUT_S", 0.05)
    assert await _listed_rows() is None
    assert all(client.stopped for client in _FakeClient.instances)


async def test_missing_sdk_returns_none_without_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _installed(monkeypatch)

    assert await _listed_rows() is None
    assert "unavailable" not in caplog.text
    assert _FakeClient.instances == []


async def test_token_is_used_and_cli_login_passes_none(monkeypatch: pytest.MonkeyPatch) -> None:
    await _listed_rows()
    assert _FakeClient.instances[-1].kwargs["github"]["token"] is None
    monkeypatch.setenv("GH_TOKEN", "gho_secret")
    await _listed_rows()
    assert _FakeClient.instances[-1].kwargs["github"]["token"] == "gho_secret"
    # Different credential source kind, different catalog key.
    assert len(_FakeClient.instances) == 2


async def test_fingerprint_follows_the_account_without_the_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.models import model_catalog_store

    keys: list[str] = []
    real = model_catalog_store.fingerprint_of
    monkeypatch.setattr(
        model_catalog_store, "fingerprint_of", lambda *parts: keys.append(real(*parts)) or keys[-1]
    )
    monkeypatch.setenv("GH_TOKEN", "gho_one")
    await _listed_rows()
    await _listed_rows()
    monkeypatch.setenv("GH_TOKEN", "gho_two")
    await _listed_rows()
    # Same account served from the catalog; another account lists its own models.
    assert len(_FakeClient.instances) == 2
    assert keys[0] == keys[1] != keys[2]
    assert not any("gho_" in key for key in keys)


def test_cli_login_account_key_is_the_login_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(copilot_cli_login, "copilot_cli_login_user", lambda: "someone")
    assert copilot_models._account_key("cli-login", None) == "someone"
    assert copilot_models._account_key("ambient-token", "gho_x") != "gho_x"


async def test_handler_serves_copilot_rows_and_falls_back() -> None:
    from omnigent._fork import patches

    patches.install()
    host = _make_host_process()
    ok = await host._handle_model_options(
        HostModelOptionsFrame(request_id="r1", harness="copilot")
    )
    assert ok.status == "ok"
    assert [row["id"] for row in ok.models] == ["gpt-5-mini", "claude-sonnet-4.5"]
    assert ok.routable_models == ["gpt-5-mini", "claude-sonnet-4.5"]
    _FakeClient.models = []
    _FakeClient.fail = True
    from omnigent.models import model_catalog_store

    model_catalog_store.catalog_path("copilot", "x").parent.mkdir(parents=True, exist_ok=True)
    for path in model_catalog_store.catalog_path("copilot", "x").parent.glob("copilot-*.json"):
        path.unlink()
    failed = await host._handle_model_options(
        HostModelOptionsFrame(request_id="r2", harness="copilot")
    )
    assert failed.status == "failed"
    assert "could not be read" in (failed.error or "")
    _cleanup_host(host)


async def test_a_slow_listing_is_answered_in_time_and_still_fills_the_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = asyncio.Event()

    async def slow(self: _FakeClient) -> list[object]:
        await release.wait()
        return list(_FakeClient.models)

    monkeypatch.setattr(_FakeClient, "list_models", slow)
    monkeypatch.setattr(copilot_models, "ANSWER_WITHIN_S", 0.05)
    host = _make_host_process()
    first = await host._handle_model_options(
        HostModelOptionsFrame(request_id="r1", harness="copilot")
    )
    assert first.status == "failed"
    assert "still loading" in (first.error or "")

    release.set()
    await asyncio.gather(*copilot_models._listings)
    second = await host._handle_model_options(
        HostModelOptionsFrame(request_id="r2", harness="copilot")
    )
    assert second.status == "ok"
    assert len(_FakeClient.instances) == 1
    _cleanup_host(host)


async def test_the_cli_probe_has_a_cache_key_of_its_sign_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.harnesses.copilot_native import main as copilot_native
    from omnigent.inner import acp_models
    from omnigent.inner.acp_executor import AcpAgentConfig

    users: list[str] = []

    async def cli_rows(_harness: str, _config: AcpAgentConfig, *, user: str | None) -> None:
        users.append(str(user))

    monkeypatch.setattr(copilot_cli_login, "copilot_cli_login_user", lambda: "someone")
    monkeypatch.setattr(acp_models, "acp_model_rows", cli_rows)
    monkeypatch.setattr(copilot_native, "resolve_copilot_executable", lambda: "copilot.exe")
    for token in ("gho_one", "gho_two"):
        monkeypatch.setenv("GH_TOKEN", token)
        await copilot_models._cli_model_listing()
    for name, value in (
        ("resolve_copilot_github_token", "gho_three"),
        ("copilot_github_host", "github.example.com"),
    ):
        monkeypatch.setattr(copilot_auth, name, lambda value=value: value)
        await copilot_models._cli_model_listing()

    assert len(set(users)) == 4
    assert not any("gho_" in user for user in users)


async def test_handler_serves_the_same_rows_for_copilot_native() -> None:
    host = _make_host_process()
    native = await host._handle_model_options(
        HostModelOptionsFrame(request_id="r1", harness="copilot-native")
    )
    assert native.status == "ok"
    assert [row["id"] for row in native.models] == ["gpt-5-mini", "claude-sonnet-4.5"]
    _cleanup_host(host)


@pytest.mark.parametrize("left", [{}, {"github_copilot_sdk": "1.0.0"}], ids=["none", "sdk-1"])
async def test_without_the_sdk_the_cli_lists_the_models_of_copilot_native_only(
    monkeypatch: pytest.MonkeyPatch, left: dict[str, str]
) -> None:
    from omnigent.harnesses.copilot_native import main as copilot_native
    from omnigent.inner import acp_models
    from omnigent.inner.acp_executor import AcpAgentConfig

    asked: list[str] = []
    users: list[str | None] = []
    name = "copilot.exe"
    monkeypatch.setattr(copilot_cli_login, "copilot_cli_login_user", lambda: "someone")

    async def cli_rows(
        _harness: str, config: AcpAgentConfig, *, user: str | None
    ) -> list[dict[str, object]]:
        asked.append(config.command)
        users.append(user)
        return [{"id": "gpt-5-mini", "model": "gpt-5-mini", "displayName": "GPT-5 mini"}]

    _installed(monkeypatch, **left)
    monkeypatch.setattr(acp_models, "acp_model_rows", cli_rows)
    monkeypatch.setattr(copilot_native, "resolve_copilot_executable", lambda: name)
    host = _make_host_process()
    native = await host._handle_model_options(
        HostModelOptionsFrame(request_id="r1", harness="copilot-native")
    )
    assert native.status == "ok"
    assert native.routable_models == ["gpt-5-mini"]
    headless = await host._handle_model_options(
        HostModelOptionsFrame(request_id="r2", harness="copilot")
    )
    assert headless.status == "failed"
    assert asked == ["copilot.exe --acp"]
    assert users == ["someone"]
    _cleanup_host(host)


async def test_a_program_under_another_name_is_refused_and_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from omnigent.harnesses.copilot_native import main as copilot_native

    monkeypatch.setattr(copilot_native, "resolve_copilot_executable", lambda: "my-copilot.exe")

    rows, reason = await copilot_models._cli_model_listing()

    assert rows is None and "not called 'copilot'" in (reason or "")
    assert "my-copilot.exe" in caplog.text


@pytest.mark.parametrize(
    ("program", "reason"),
    [
        (None, "program was not found"),
        ("my-copilot.exe", "not called 'copilot'"),
        ("copilot.exe", "may not be signed in"),
    ],
    ids=["no-program", "other-name", "no-answer"],
)
async def test_without_the_sdk_copilot_native_says_why_it_has_no_models(
    monkeypatch: pytest.MonkeyPatch, program: str | None, reason: str
) -> None:
    import click

    from omnigent.harnesses.copilot_native import main as copilot_native
    from omnigent.inner import acp_models

    probed: list[object] = []

    def resolve() -> str:
        if program is None:
            raise click.ClickException("not installed")
        return program

    async def no_rows(_harness: str, config: object, **_options: object) -> None:
        probed.append(config)

    _installed(monkeypatch)
    monkeypatch.setattr(acp_models, "acp_model_rows", no_rows)
    monkeypatch.setattr(copilot_native, "resolve_copilot_executable", resolve)
    host = _make_host_process()
    result = await host._handle_model_options(
        HostModelOptionsFrame(request_id="r1", harness="copilot-native")
    )
    assert result.status == "failed"
    assert reason in (result.error or "")
    assert len(probed) == (program == "copilot.exe")
    _cleanup_host(host)


async def test_rejected_credential_fails_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from omnigent._fork import patches

    patches.install()
    monkeypatch.setenv("GH_TOKEN", "gho_without_copilot")
    rejection = (
        "JSON-RPC Error -32603: Request models.list failed with message: GenericFailure, "
        '{"kind":"http","status":403,"statusText":"Forbidden",'
        '"body":"unauthorized: not authorized to use this Copilot feature\\n"}'
    )

    async def rejected(self: _FakeClient) -> list[object]:
        raise RuntimeError(rejection)

    monkeypatch.setattr(_FakeClient, "list_models", rejected)
    host = _make_host_process()
    result = await host._handle_model_options(
        HostModelOptionsFrame(request_id="r1", harness="copilot")
    )

    assert result.status == "failed"
    assert result.error == (
        "GitHub Copilot rejected the GitHub token from the environment or the gh CLI "
        "(HTTP 403: unauthorized: not authorized to use this Copilot feature). "
        + copilot_models.NOT_ALLOWED_HINT
    )
    assert "Traceback" not in caplog.text
    _cleanup_host(host)


async def test_a_failed_listing_is_not_retried_until_it_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Each probe starts the Copilot CLI, so a failing host must not pay it on every picker open.
    _FakeClient.fail = True
    assert await _listed_rows() is None
    assert await _listed_rows() is None
    assert len(_FakeClient.instances) == 1

    _FakeClient.fail = False
    monkeypatch.setattr(copilot_models, "FAILURE_RETRY_AFTER_S", 0.0)
    assert await _listed_rows() is not None
    assert len(_FakeClient.instances) == 2
    assert copilot_models._recent_failures == {}


def test_rejection_reason_is_capped_and_redacts_tokens() -> None:
    body = "bad credential ghp_" + "a" * 36 + " Bearer abc.def " + "x" * 400
    error = RuntimeError(f'{{"status":401,"body":"{body}"}}')

    reason = copilot_models._rejection("ambient-token", error) or ""

    assert "ghp_" not in reason
    assert "abc.def" not in reason
    assert reason.count("[redacted]") == 2
    assert len(reason) < 200 + len(copilot_cli_login.COPILOT_LOGIN_HINT) + 120


def test_auto_is_marked_as_the_default_model() -> None:
    # The picker labels a harness by its default model; Copilot's "auto" lets the service choose.
    models = [SimpleNamespace(id="auto", name="Auto"), SimpleNamespace(id="gpt-6-luna", name=None)]

    rows = copilot_models._rows(models)

    assert rows[0] == {"id": "auto", "model": "auto", "displayName": "Auto", "isDefault": True}
    assert "isDefault" not in rows[1]


def test_rows_carry_each_models_supported_efforts() -> None:
    # The launch picker offers only the efforts the selected model accepts.
    models = [
        SimpleNamespace(
            id="claude-opus-5",
            name="Claude Opus 5",
            supported_reasoning_efforts=["low", "medium", "high", "max"],
            default_reasoning_effort="high",
        ),
        SimpleNamespace(id="gpt-5-mini", name="GPT-5 mini", supported_reasoning_efforts=None),
    ]

    rows = copilot_models._rows(models)

    assert rows[0]["supportedReasoningEfforts"] == [
        {"reasoningEffort": "low"},
        {"reasoningEffort": "medium"},
        {"reasoningEffort": "high"},
        {"reasoningEffort": "max"},
    ]
    assert rows[0]["defaultReasoningEffort"] == "high"
    assert "supportedReasoningEfforts" not in rows[1]
    assert "defaultReasoningEffort" not in rows[1]
