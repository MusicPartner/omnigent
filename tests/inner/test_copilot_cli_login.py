"""Fork-owned tests: the Copilot CLI login as a credential when no token resolves."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import omnigent.onboarding.copilot_auth as copilot_auth
import omnigent.onboarding.harness_readiness as harness_readiness
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.inner.executor import ExecutorError
from omnigent.onboarding import copilot_cli_login
from omnigent.onboarding.copilot_cli_login import COPILOT_LOGIN_HINT
from tests.inner.test_copilot_executor import _install_fake_copilot, _user


@pytest.fixture(autouse=True)
def _isolated_credentials(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    for var in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    home = tmp_path / "copilot-home"
    home.mkdir()
    monkeypatch.setenv("COPILOT_HOME", str(home))
    monkeypatch.setattr(copilot_cli_login, "IS_WINDOWS", True)
    monkeypatch.setattr(copilot_auth, "gh_cli_github_token", lambda host=None: None)
    monkeypatch.setattr(copilot_auth, "copilot_github_token_configured", lambda config=None: False)
    monkeypatch.setattr(copilot_auth, "copilot_github_host", lambda config=None: None)
    monkeypatch.setattr(harness_readiness, "_binary_availability_reason", lambda key: True)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: True)
    return home


def _write_login(home: Path, *, host: str = "https://github.com") -> None:
    user = {"host": host, "login": "someone"}
    body = {"lastLoggedInUser": user, "loggedInUsers": [user]}
    (home / "config.json").write_text("// managed by the CLI\n" + json.dumps(body), "utf-8")


def test_login_present_reads_only_login_labels(_isolated_credentials: Path) -> None:
    assert copilot_cli_login.copilot_cli_login_present() is False
    _write_login(_isolated_credentials)
    assert copilot_cli_login.copilot_cli_login_present() is True
    assert copilot_cli_login.copilot_cli_login_present("github.com") is True
    assert copilot_cli_login.copilot_cli_login_present("acme.ghe.com") is False


@pytest.mark.parametrize("users", [5, "someone", {"login": "someone"}, None])
def test_malformed_logged_in_users_is_ignored(_isolated_credentials: Path, users: object) -> None:
    body = {"loggedInUsers": users}
    (_isolated_credentials / "config.json").write_text(json.dumps(body), "utf-8")
    assert copilot_cli_login.copilot_cli_login_present() is False


def test_readiness_ready_with_cli_login_and_no_token(_isolated_credentials: Path) -> None:
    _write_login(_isolated_credentials)
    assert harness_readiness._harness_availability("copilot") is True


def test_readiness_not_ready_without_token_or_login() -> None:
    assert harness_readiness._harness_availability("copilot") is not True


def test_readiness_keeps_token_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "gho_x")
    assert harness_readiness._harness_availability("copilot") is True


def test_a_cli_login_does_not_stand_in_for_a_provider_without_a_key(
    monkeypatch: pytest.MonkeyPatch, _isolated_credentials: Path, tmp_path: Path
) -> None:
    _write_login(_isolated_credentials)
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ROUTER_KEY", raising=False)
    monkeypatch.delenv("OMNIGENT_ROUTER_KEY", raising=False)
    router = {
        "kind": "gateway",
        "openai": {"base_url": "https://llm.example.com/v1", "api_key_ref": "env:ROUTER_KEY"},
    }
    (tmp_path / "config.yaml").write_text(
        json.dumps(
            {
                "providers": {"router": router},
                "copilot": {"backend": "provider", "provider": "router"},
            }
        ),
        "utf-8",
    )

    assert harness_readiness._harness_availability("copilot") is False


async def test_client_gets_no_token_so_the_sdk_uses_the_cli_login(
    monkeypatch: pytest.MonkeyPatch, _isolated_credentials: Path
) -> None:
    _write_login(_isolated_credentials)
    state = _install_fake_copilot(monkeypatch, [[]])
    ex = CopilotExecutor()
    async for _ in ex.run_turn([_user("hi")], tools=[], system_prompt=""):
        pass
    assert state["client_kwargs"][0]["github"]["token"] is None
    await ex.close()


async def test_configured_token_still_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPILOT_GITHUB_TOKEN", "gho_env")
    state = _install_fake_copilot(monkeypatch, [[]])
    ex = CopilotExecutor()
    async for _ in ex.run_turn([_user("hi")], tools=[], system_prompt=""):
        pass
    assert state["client_kwargs"][0]["github"]["token"] == "gho_env"
    await ex.close()


@pytest.mark.parametrize(
    ("logged_in", "env_token", "expected"),
    [
        # The Copilot CLI's order: token env vars, then its own login, then the gh CLI.
        (True, None, None),
        (False, None, "gho_gh_cli"),
        (True, "gho_env", "gho_env"),
    ],
)
async def test_copilot_login_comes_before_the_gh_cli_token(
    monkeypatch: pytest.MonkeyPatch,
    _isolated_credentials: Path,
    logged_in: bool,
    env_token: str | None,
    expected: str | None,
) -> None:
    monkeypatch.setattr(copilot_auth, "gh_cli_github_token", lambda host=None: "gho_gh_cli")
    if logged_in:
        _write_login(_isolated_credentials)
    if env_token:
        monkeypatch.setenv("GH_TOKEN", env_token)
    state = _install_fake_copilot(monkeypatch, [[]])
    ex = CopilotExecutor()
    async for _ in ex.run_turn([_user("hi")], tools=[], system_prompt=""):
        pass
    assert state["client_kwargs"][0]["github"]["token"] == expected
    await ex.close()


def test_a_login_for_another_host_keeps_the_gh_cli_token(
    monkeypatch: pytest.MonkeyPatch, _isolated_credentials: Path
) -> None:
    from omnigent.inner import copilot_executor

    monkeypatch.setattr(copilot_auth, "gh_cli_github_token", lambda host=None: "gho_gh_cli")
    _write_login(_isolated_credentials, host="https://acme.ghe.com")
    assert copilot_executor._ambient_github_token() == "gho_gh_cli"
    assert copilot_executor._ambient_github_token("acme.ghe.com") is None


@pytest.mark.parametrize("managed", [False, True])
async def test_only_github_auth_failure_suggests_copilot_login(
    monkeypatch: pytest.MonkeyPatch,
    managed: bool,
) -> None:
    from omnigent.inner.copilot_provider import copilot_route

    _install_fake_copilot(monkeypatch, [[]], start_exc=RuntimeError("not authenticated"))
    executor = CopilotExecutor()
    if managed:
        executor._managed_provider = copilot_route("https://api.example.com", "fixture-key", ())
    events = [e async for e in executor.run_turn([_user("hi")], [], "")]
    errors = [e for e in events if isinstance(e, ExecutorError)]
    assert errors and "not authenticated" in errors[0].message
    assert (COPILOT_LOGIN_HINT in errors[0].message) is not managed


async def test_start_failure_with_a_token_keeps_the_original_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_copilot(monkeypatch, [[]], start_exc=RuntimeError("boom"))
    events = [
        e async for e in CopilotExecutor(github_token="gho_x").run_turn([_user("hi")], [], "")
    ]
    errors = [e for e in events if isinstance(e, ExecutorError)]
    assert errors and "copilot login" not in errors[0].message


def _fail_start_without_token(monkeypatch: pytest.MonkeyPatch, message: str) -> None:
    """Make the fake client's start fail only when no token is passed (a stale CLI login)."""
    import sys

    fake_client = sys.modules["copilot"].CopilotClient

    class _StaleLoginClient(fake_client):  # type: ignore[misc, valid-type]
        async def start(self) -> None:
            await super().start()
            if self._token is None:
                raise RuntimeError(message)

        def __init__(self, **kwargs: object) -> None:
            super().__init__(**kwargs)
            self._token = (kwargs.get("github") or {}).get("token")

    monkeypatch.setattr(sys.modules["copilot"], "CopilotClient", _StaleLoginClient)


async def test_stale_login_retries_once_with_the_gh_cli_token(
    monkeypatch: pytest.MonkeyPatch, _isolated_credentials: Path
) -> None:
    _write_login(_isolated_credentials)
    monkeypatch.setattr(copilot_auth, "gh_cli_github_token", lambda host=None: "gho_gh_cli")
    state = _install_fake_copilot(monkeypatch, [[]])
    _fail_start_without_token(monkeypatch, "HTTP 401 unauthorized")
    ex = CopilotExecutor()
    events = [e async for e in ex.run_turn([_user("hi")], tools=[], system_prompt="")]
    assert not [e for e in events if isinstance(e, ExecutorError)]
    assert [kwargs["github"]["token"] for kwargs in state["client_kwargs"]] == [None, "gho_gh_cli"]
    await ex.close()


async def test_stale_login_and_failing_gh_token_report_both(
    monkeypatch: pytest.MonkeyPatch, _isolated_credentials: Path
) -> None:
    _write_login(_isolated_credentials)
    monkeypatch.setattr(copilot_auth, "gh_cli_github_token", lambda host=None: "gho_gh_cli")
    state = _install_fake_copilot(monkeypatch, [[]], start_exc=RuntimeError("401 unauthorized"))
    events = [e async for e in CopilotExecutor().run_turn([_user("hi")], [], "")]
    errors = [e for e in events if isinstance(e, ExecutorError)]
    assert errors and "gh CLI token" in errors[0].message
    assert COPILOT_LOGIN_HINT in errors[0].message
    assert [kwargs["github"]["token"] for kwargs in state["client_kwargs"]] == [None, "gho_gh_cli"]


async def test_stale_login_does_not_retry_a_non_auth_failure(
    monkeypatch: pytest.MonkeyPatch, _isolated_credentials: Path
) -> None:
    _write_login(_isolated_credentials)
    monkeypatch.setattr(copilot_auth, "gh_cli_github_token", lambda host=None: "gho_gh_cli")
    state = _install_fake_copilot(monkeypatch, [[]], start_exc=RuntimeError("CLI version skew"))
    events = [e async for e in CopilotExecutor().run_turn([_user("hi")], [], "")]
    errors = [e for e in events if isinstance(e, ExecutorError)]
    assert errors and "CLI version skew" in errors[0].message
    assert [kwargs["github"]["token"] for kwargs in state["client_kwargs"]] == [None]


@pytest.mark.parametrize("message", ["token limit exceeded", "credential helper crashed"])
async def test_stale_login_does_not_retry_on_words_that_only_look_like_auth(
    monkeypatch: pytest.MonkeyPatch, _isolated_credentials: Path, message: str
) -> None:
    _write_login(_isolated_credentials)
    monkeypatch.setattr(copilot_auth, "gh_cli_github_token", lambda host=None: "gho_gh_cli")
    state = _install_fake_copilot(monkeypatch, [[]], start_exc=RuntimeError(message))
    events = [e async for e in CopilotExecutor().run_turn([_user("hi")], [], "")]
    assert [e for e in events if isinstance(e, ExecutorError)]
    assert [kwargs["github"]["token"] for kwargs in state["client_kwargs"]] == [None]


async def test_launch_errors_never_echo_a_token(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "gho_" + "A1" * 18
    _install_fake_copilot(
        monkeypatch, [[]], start_exc=RuntimeError(f"401 unauthorized: Bearer {secret}")
    )
    events = [e async for e in CopilotExecutor().run_turn([_user("hi")], [], "")]
    errors = [e for e in events if isinstance(e, ExecutorError)]
    assert errors and secret not in errors[0].message and "[redacted]" in errors[0].message


def test_login_user_reads_the_last_login(_isolated_credentials: Path) -> None:
    assert copilot_cli_login.copilot_cli_login_user() is None
    _write_login(_isolated_credentials)
    assert copilot_cli_login.copilot_cli_login_user() == "someone"


@pytest.mark.parametrize("logged_in", [True, False])
def test_readiness_needs_the_sdk_even_with_a_credential(
    monkeypatch: pytest.MonkeyPatch, _isolated_credentials: Path, logged_in: bool
) -> None:
    if logged_in:
        _write_login(_isolated_credentials)
    else:
        monkeypatch.setenv("GH_TOKEN", "gho_x")
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: False)

    assert harness_readiness._harness_availability("copilot") == "binary-missing"


async def test_start_failure_without_login_keeps_a_non_auth_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_copilot(monkeypatch, [[]], start_exc=RuntimeError("start timed out"))
    events = [e async for e in CopilotExecutor().run_turn([_user("hi")], [], "")]
    errors = [e for e in events if isinstance(e, ExecutorError)]
    assert errors and "start timed out" in errors[0].message
    assert COPILOT_LOGIN_HINT not in errors[0].message


@pytest.mark.parametrize(
    ("status", "shown"),
    [
        (
            "✓ Copilot now uses Databricks (Copilot)",
            "✓ GitHub Copilot now uses Databricks (Copilot)",
        ),
        ("✓ Removed Copilot GitHub token", "✓ Removed GitHub Copilot token"),
        (
            "✓ Cleared Copilot GitHub Enterprise host",
            "✓ Cleared GitHub Copilot GitHub Enterprise host",
        ),
        ("✓ GitHub Copilot is installed", "✓ GitHub Copilot is installed"),
        (None, None),
    ],
)
def test_setup_texts_say_the_full_name(status: str | None, shown: str | None) -> None:
    header, shown_status = copilot_cli_login.named_setup_texts("Copilot — ready", status)

    assert (header, shown_status) == ("GitHub Copilot — ready", shown)
