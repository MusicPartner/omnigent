"""The host signs GitHub Copilot in and out, and stores its token, with a runtime that is faked."""

from __future__ import annotations

import asyncio
import logging
import sys
from types import SimpleNamespace
from typing import Any

import httpx
import keyring
import keyring.errors
import pytest

from omnigent.host.frames import (
    HostHarnessLoginCancelFrame,
    HostHarnessLoginCompletedFrame,
    HostHarnessLoginFrame,
    HostHarnessLogoutFrame,
    HostStoreSecretFrame,
    decode_host_frame,
)
from omnigent.onboarding import copilot_account_change as change
from omnigent.onboarding.copilot_auth import resolve_copilot_github_token
from tests.host.test_connect import _FakeTunnel, _make_host_process

FORMS = ["copilot", "copilot-native", "acp:copilot-cli"]
_TOKEN_VARIABLES = ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")
_RUNTIME_IS_HERE = change._runtime_is_here
_SDK_INSTALLED = "omnigent.onboarding.fork_copilot_install.copilot_sdk_is_installed"
_USER_CODE = "ABCD-1234"
_CODE = {
    "kind": "device-code",
    "userCode": _USER_CODE,
    "verificationUri": "https://github.com/login/device",
}
_TOKEN = "gho_" + "a" * 36
_SECRET_TEXT = f"refused {_TOKEN} for {_USER_CODE}"
_CLEAN_TEXT = "refused [redacted] for [redacted]"


class _Runtime:
    """Copilot's runtime: it answers each call from *answers* and keeps what it was asked."""

    def __init__(self, **answers: Any) -> None:
        self.answers = {"begin": {"flowId": "flow-1", "step": _CODE}, "cancel": {}, **answers}
        self.asked: list[tuple[str, Any]] = []
        self.signed_out: list[Any] = []
        self.stopped = 0
        self.rpc = SimpleNamespace(account=self)
        self._client = self
        self._cli_process = SimpleNamespace(pid=4321)

    async def request(self, method: str, params: dict[str, Any], **_options: Any) -> Any:
        name = method.removeprefix("account.deviceCodeLogin.")
        self.asked.append((name, params))
        answer = self.answers.get(name)
        if answer is None:
            await asyncio.Event().wait()
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def get_current_auth(self, **_options: Any) -> Any:
        return SimpleNamespace(auth_info=self.answers["auth"])

    async def logout(self, request: Any, **_options: Any) -> Any:
        if error := self.answers.get("logout"):
            raise error
        self.signed_out.append(request.auth_info)
        self.answers["auth"] = self.answers.get("left")
        return SimpleNamespace(has_more_users=self.answers.get("more", False))

    async def stop(self) -> None:
        self.stopped += 1


async def _no_accounts(*_args: Any, **_options: Any) -> dict[str, Any]:
    return {}


@pytest.fixture(autouse=True)
def quick_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """The host looks at no program and no account of this machine."""
    monkeypatch.setattr("omnigent.host.connect.configured_harness_map", dict)
    monkeypatch.setattr("omnigent.host.connect.HostProcess._probe_harness_accounts", _no_accounts)
    monkeypatch.setattr(change, "_runtime_is_here", lambda: True)
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIGENT_DISABLE_KEYRING", "1")
    for name in _TOKEN_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(httpx, "get", lambda _url, **_options: httpx.Response(200))
    monkeypatch.setattr(_SDK_INSTALLED, lambda: False)


@pytest.fixture
def use(monkeypatch: pytest.MonkeyPatch) -> Any:
    def start(runtime: _Runtime) -> _Runtime:
        async def client() -> _Runtime:
            return runtime

        monkeypatch.setattr(change, "_start_client", client)
        return runtime

    monkeypatch.setitem(sys.modules, "copilot", SimpleNamespace())
    monkeypatch.setitem(
        sys.modules, "copilot.rpc", SimpleNamespace(AccountLogoutRequest=SimpleNamespace)
    )
    return start


def _login(harness: str) -> HostHarnessLoginFrame:
    return HostHarnessLoginFrame(request_id="start", harness=harness, login_id="login-1")


async def _completed(tunnel: _FakeTunnel) -> HostHarnessLoginCompletedFrame:
    async with asyncio.timeout(5):
        while True:
            for raw in tunnel.sent:
                frame = decode_host_frame(raw)
                if isinstance(frame, HostHarnessLoginCompletedFrame):
                    return frame
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("harness", FORMS)
@pytest.mark.parametrize(
    ("answer", "success", "reason"),
    [
        ({"kind": "completed", "result": {"status": "completed"}}, True, None),
        ({"kind": "completed", "result": {"status": "declined"}}, False, "did not sign"),
        ({"kind": "error", "message": _SECRET_TEXT}, False, _CLEAN_TEXT),
        (RuntimeError(_SECRET_TEXT), False, _CLEAN_TEXT),
        (TimeoutError(), False, "gave no reason"),
        # Storing it in a plain file is a person's decision, so nothing is kept.
        (
            {"kind": "completed", "result": {"status": "needs-plaintext-consent"}},
            False,
            "copilot login",
        ),
        (RuntimeError("Method not found"), False, "Method not found. Run `copilot login`"),
        # Neither is a sign-in that the runtime confirmed.
        ({"kind": "completed"}, False, "copilot login"),
        ("signed in", False, "copilot login"),
    ],
    ids=[
        "signed-in",
        "declined",
        "error",
        "raised",
        "silent",
        "plain-file",
        "missing-call",
        "no-status",
        "another-answer",
    ],
)
async def test_a_sign_in_shows_the_code_and_then_its_result(
    use: Any,
    caplog: pytest.LogCaptureFixture,
    harness: str,
    answer: Any,
    success: bool,
    reason: str | None,
) -> None:
    caplog.set_level(logging.DEBUG)
    runtime = use(_Runtime(advance=answer))
    host, tunnel = _make_host_process(), _FakeTunnel()

    started = await host._handle_harness_login(tunnel, _login(harness))  # type: ignore[arg-type]

    assert (started.status, started.user_code) == ("ok", _USER_CODE), started.error
    assert started.verification_url == "https://github.com/login/device"
    done = await _completed(tunnel)
    assert (done.success, done.expired) == (success, False)
    assert (done.error is None) if reason is None else (reason in (done.error or ""))
    for text in ("".join(tunnel.sent), caplog.text):
        assert _TOKEN not in text
        assert _USER_CODE not in text
    assert "allowPlaintext" not in str(runtime.asked)
    assert runtime.stopped == 1


async def test_a_cancelled_sign_in_withdraws_the_code(use: Any) -> None:
    runtime = use(_Runtime(advance=None))
    host, tunnel = _make_host_process(), _FakeTunnel()
    await host._handle_harness_login(tunnel, _login("copilot"))  # type: ignore[arg-type]
    assert 4321 in host._tracked_runner_pids()

    second = await host._handle_harness_login(  # type: ignore[arg-type]
        tunnel,
        HostHarnessLoginFrame(request_id="again", harness="copilot-native", login_id="login-2"),
    )
    assert second.status == "busy"
    cancelled = await host._handle_harness_login_cancel(
        HostHarnessLoginCancelFrame(request_id="cancel", login_id="login-1")
    )

    assert (cancelled.status, cancelled.error) == ("ok", None)
    assert ("cancel", {"flowId": "flow-1"}) in runtime.asked
    assert runtime.stopped == 1
    assert host._active_harness_logins == {}


@pytest.mark.parametrize(
    ("answer", "said"),
    [(RuntimeError(_SECRET_TEXT), _CLEAN_TEXT), (None, "did not answer in time")],
    ids=["refused", "silent"],
)
async def test_a_sign_in_ends_when_its_code_cannot_be_withdrawn(
    use: Any, monkeypatch: pytest.MonkeyPatch, answer: Any, said: str
) -> None:
    monkeypatch.setattr(change, "_CANCEL_TIMEOUT_S", 0.05)
    runtime = use(_Runtime(advance=None, cancel=answer))
    host, tunnel = _make_host_process(), _FakeTunnel()
    await host._handle_harness_login(tunnel, _login("copilot"))  # type: ignore[arg-type]

    cancelled = await host._handle_harness_login_cancel(
        HostHarnessLoginCancelFrame(request_id="cancel", login_id="login-1")
    )

    assert cancelled.status == "ok"
    assert said in (cancelled.error or "")
    assert runtime.stopped == 1
    assert host._active_harness_logins == {}


async def test_a_sign_in_that_nobody_finishes_expires(
    use: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("omnigent.host.connect.HARNESS_LOGIN_COMPLETION_TIMEOUT_S", 0.05)
    runtime = use(_Runtime(advance=None))
    host, tunnel = _make_host_process(), _FakeTunnel()
    await host._handle_harness_login(tunnel, _login("copilot"))  # type: ignore[arg-type]

    done = await _completed(tunnel)

    assert (done.success, done.expired) == (False, True)
    assert ("cancel", {"flowId": "flow-1"}) in runtime.asked
    async with asyncio.timeout(5):
        while host._active_harness_logins or not runtime.stopped:
            await asyncio.sleep(0.01)


async def test_a_sign_in_ends_with_the_connection_to_the_server(use: Any) -> None:
    runtime = use(_Runtime(advance=None))
    host, tunnel = _make_host_process(), _FakeTunnel()
    await host._handle_harness_login(tunnel, _login("copilot"))  # type: ignore[arg-type]

    await host._cancel_all_harness_logins()

    assert ("cancel", {"flowId": "flow-1"}) in runtime.asked
    assert runtime.stopped >= 1
    assert host._active_harness_logins == {}


@pytest.mark.parametrize(
    ("answers", "said"),
    [
        ({"begin": RuntimeError(_SECRET_TEXT)}, _CLEAN_TEXT),
        ({"begin": {"flowId": "flow-1"}}, "no one-time code"),
        ({"begin": None}, "did not answer in time"),
    ],
    ids=["another-runtime", "no-code", "silent"],
)
async def test_a_runtime_without_the_sign_in_names_the_command(
    use: Any, monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any], said: str
) -> None:
    monkeypatch.setattr(change, "_START_TIMEOUT_S", 0.05)
    runtime = use(_Runtime(**answers))
    host, tunnel = _make_host_process(), _FakeTunnel()

    failed = await host._handle_harness_login(tunnel, _login("copilot"))  # type: ignore[arg-type]

    assert failed.status == "failed"
    assert said in (failed.error or "")
    assert "copilot login" in (failed.error or "")
    assert _TOKEN not in (failed.error or "")
    assert runtime.stopped == 1


async def test_a_first_start_that_downloads_the_runtime_says_so(
    use: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(change, "_START_TIMEOUT_S", 0.05)
    monkeypatch.setattr(change, "_runtime_is_here", lambda: False)
    use(_Runtime(begin=None))

    failed = await _make_host_process()._handle_harness_login(
        _FakeTunnel(),  # type: ignore[arg-type]
        _login("copilot"),
    )

    assert failed.status == "failed"
    assert (failed.error or "").endswith(
        "GitHub Copilot downloads its runtime at its first start. Try again in a few minutes."
    )


@pytest.mark.parametrize(("passed_on", "here"), [("", False), ("COPILOT_CLI_PATH", True)])
def test_a_runtime_that_only_the_host_knows_is_still_downloaded(
    monkeypatch: pytest.MonkeyPatch, passed_on: str, here: bool
) -> None:
    monkeypatch.setattr(
        "omnigent.onboarding.fork_copilot_install.copilot_sdk_is_installed", lambda: False
    )
    monkeypatch.setenv("COPILOT_CLI_PATH", "copilot")
    monkeypatch.setenv("OMNIGENT_RUNNER_ENV_PASSTHROUGH", passed_on)

    assert _RUNTIME_IS_HERE() is here


async def test_without_the_sdk_the_command_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("omnigent.onboarding.copilot_auth.copilot_sdk_installed", lambda: False)
    host, tunnel = _make_host_process(), _FakeTunnel()

    failed = await host._handle_harness_login(tunnel, _login("copilot"))  # type: ignore[arg-type]

    assert failed.status == "failed"
    assert "copilot login" in (failed.error or "")


def _user(login: str) -> SimpleNamespace:
    return SimpleNamespace(type="user", host="https://github.com", login=login)


_GH_CLI = SimpleNamespace(type="gh-cli", host="https://github.com", login="octo-cat")


async def _sign_out(harness: str = "copilot") -> Any:
    return await _make_host_process()._handle_harness_logout(
        HostHarnessLogoutFrame(request_id="out", harness=harness)
    )


@pytest.mark.parametrize("harness", FORMS)
async def test_sign_out_ends_copilots_own_sign_in(use: Any, harness: str) -> None:
    runtime = use(_Runtime(auth=_user("octo-cat")))

    result = await _sign_out(harness)

    assert (result.status, result.error) == ("ok", None)
    assert runtime.signed_out == [_user("octo-cat")]
    assert runtime.stopped == 1


@pytest.mark.parametrize(
    ("answers", "stays"),
    [
        ({"left": _GH_CLI}, "the GitHub CLI"),
        ({"left": _user("other-user"), "more": True}, "the account other-user"),
        ({"more": True}, "another account of GitHub Copilot"),
    ],
    ids=["github-cli", "next-account", "more-accounts"],
)
async def test_sign_out_names_what_stays_signed_in(
    use: Any, answers: dict[str, Any], stays: str
) -> None:
    use(_Runtime(auth=_user("octo-cat"), **answers))

    result = await _sign_out()

    assert (result.status, result.error) == ("ok", f"Still signed in: {stays}.")


async def test_sign_out_names_a_token_that_goes_first(
    use: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Sessions get the first only, so the second signs nobody in.
    monkeypatch.setenv("GH_TOKEN", _TOKEN)
    monkeypatch.setenv("GITHUB_TOKEN", _TOKEN)
    monkeypatch.setenv("OMNIGENT_RUNNER_ENV_PASSTHROUGH", "GH_TOKEN")
    assert change.store_copilot_token("github_pat_example") is None
    use(_Runtime(auth=_user("octo-cat")))

    result = await _sign_out()

    assert (result.status, result.error) == (
        "ok",
        "Still signed in: the GitHub token of `omni setup`, the variable GH_TOKEN. "
        "Sessions use the GitHub token of `omni setup` before an account that signs in.",
    )


@pytest.mark.parametrize(
    ("auth", "stays"),
    [(_GH_CLI, " Still signed in: the GitHub CLI."), (None, "")],
    ids=["another-programs", "none"],
)
async def test_sign_out_says_that_it_had_nothing_to_end(use: Any, auth: Any, stays: str) -> None:
    runtime = use(_Runtime(auth=auth))

    result = await _sign_out()

    # A switch of the account goes on to the sign-in then.
    said = f"GitHub Copilot had no sign-in of its own to end.{stays}"
    assert (result.status, result.error) == ("ok", said)
    assert runtime.signed_out == []
    assert runtime.stopped == 1


async def test_sign_out_fails_when_the_same_account_stays(use: Any) -> None:
    use(_Runtime(auth=_user("octo-cat"), left=_user("octo-cat")))

    result = await _sign_out()

    assert result.status == "failed"
    assert "still signed in with the same account" in (result.error or "")


async def test_a_failed_sign_out_says_why_without_a_secret(use: Any) -> None:
    runtime = use(_Runtime(auth=_user("octo-cat"), logout=RuntimeError(_SECRET_TEXT)))

    result = await _sign_out()

    assert result.status == "failed"
    assert _CLEAN_TEXT in (result.error or "")
    # It was the sign-out that failed, so a command to sign in would mislead.
    assert "copilot login" not in (result.error or "")
    assert runtime.stopped == 1


async def test_the_runtime_starts_without_a_token_and_logs_no_secret(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    started: dict[str, Any] = {}

    class _Client:
        def __init__(self, **options: Any) -> None:
            started.update(options)

        async def start(self) -> None:
            sdk = logging.getLogger("copilot.client")
            sdk.warning("[CLI] %s", _SECRET_TEXT)
            try:
                raise RuntimeError(_SECRET_TEXT)
            except RuntimeError:
                logging.getLogger("copilot._jsonrpc").warning("call failed", exc_info=True)
            sdk.warning("[CLI] %s", "ready")

    connection = SimpleNamespace(for_spawned_stdio=lambda *, env: env)
    module = SimpleNamespace(CopilotClient=_Client, RuntimeConnection=connection)
    monkeypatch.setitem(sys.modules, "copilot", module)
    monkeypatch.setattr("omnigent.onboarding.copilot_auth.copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(
        "omnigent.inner.copilot_executor._configured_github_host", lambda: "tenant.ghe.com"
    )
    for name in _TOKEN_VARIABLES:
        monkeypatch.setenv(name, _TOKEN)
    # Sessions would get them, and the runtime still does not.
    monkeypatch.setenv("OMNIGENT_RUNNER_ENV_PASSTHROUGH", ",".join(_TOKEN_VARIABLES))
    monkeypatch.setenv("EXAMPLE_HOST_SECRET", "of-the-host-only")
    caplog.set_level(logging.DEBUG)

    await change._start_client()

    env = started["runtime"]
    assert _TOKEN not in env.values()
    assert "EXAMPLE_HOST_SECRET" not in env
    assert "PATH" in {name.upper() for name in env}
    assert started["github"] == {"token": None}
    assert env["COPILOT_TELEMETRY_DISABLED"] == "true"
    assert env["COPILOT_AUTO_UPDATE"] == "false"
    assert "tenant.ghe.com" in env.values()
    assert _TOKEN not in caplog.text
    assert _USER_CODE not in caplog.text
    assert "[CLI] " + _CLEAN_TEXT in caplog.text
    assert "call failed" in caplog.text
    assert "[CLI] ready" in caplog.text


@pytest.mark.parametrize(
    ("harness", "kind", "secret", "stored"),
    [
        *((form, "key", "github_pat_example", True) for form in FORMS),
        ("copilot", "key", "ghp_classic", False),
        ("copilot", "key", "", False),
        ("copilot", "gateway", "github_pat_example", False),
        ("copilot", "adopt", "github_pat_example", False),
    ],
)
def test_a_token_goes_where_omni_setup_puts_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
    caplog: pytest.LogCaptureFixture,
    harness: str,
    kind: str,
    secret: str,
    stored: bool,
) -> None:
    from omnigent.onboarding import secrets
    from omnigent.onboarding.provider_config import load_config

    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("OMNIGENT_DISABLE_KEYRING", "1")
    monkeypatch.setattr("omnigent.host.connect.configured_harness_map", lambda: {"copilot": True})
    caplog.set_level(logging.DEBUG)

    result = _make_host_process()._handle_store_secret(
        HostStoreSecretFrame(
            request_id="token", harness=harness, kind=kind, secret_value=secret or None
        )
    )

    assert (result.status == "ok") is stored, result.error
    assert secret == "" or secret not in (result.error or "") + caplog.text
    block = load_config().get("copilot")
    if stored:
        assert result.configured_harnesses == {"copilot": True}
        assert block == {"github_token_ref": "keychain:copilot"}
        assert secrets.load_secret("copilot") == secret
    else:
        assert block is None
        assert secrets.load_secret("copilot") is None


_NEW = "github_pat_new"
_EARLIER = "github_pat_earlier"


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (httpx.Response(401), "GitHub refused the token (HTTP 401), so nothing changed"),
        (httpx.Response(403), "GitHub refused the token (HTTP 403), so nothing changed"),
        (httpx.Response(502), "GitHub did not check the token (HTTP 502), so nothing changed"),
        (
            httpx.ConnectError(f"no way out for {_NEW}"),
            "could not ask GitHub about the token (ConnectError), so nothing changed",
        ),
    ],
    ids=["refused", "forbidden", "broken", "unreachable"],
)
def test_a_token_that_github_does_not_take_replaces_none(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    answer: httpx.Response | Exception,
    said: str,
) -> None:
    def get(_url: str, **_options: Any) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer

    assert change.store_copilot_token(_EARLIER) is None
    monkeypatch.setattr(httpx, "get", get)
    caplog.set_level(logging.DEBUG)

    assert change.store_copilot_token(_NEW) == said

    assert resolve_copilot_github_token() == _EARLIER
    assert _NEW not in caplog.text and _EARLIER not in caplog.text


@pytest.mark.parametrize(
    ("host", "api"),
    [
        (None, "https://api.github.com"),
        ("tenant.ghe.com", "https://api.tenant.ghe.com"),
        ("github.example.com", "https://github.example.com/api/v3"),
    ],
)
def test_the_host_of_the_sessions_checks_the_token(
    monkeypatch: pytest.MonkeyPatch, host: str | None, api: str
) -> None:
    asked: list[tuple[str, dict[str, str]]] = []

    def get(url: str, *, headers: dict[str, str], **_options: Any) -> httpx.Response:
        asked.append((url, headers))
        return httpx.Response(200)

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr("omnigent.inner.copilot_executor._configured_github_host", lambda: host)
    assert change.store_copilot_token(_NEW) is None
    assert asked == [(f"{api}/user", {"Authorization": f"Bearer {_NEW}"})]


@pytest.mark.parametrize("earlier", [_EARLIER, None], ids=["replaces", "first"])
@pytest.mark.parametrize("comes_back", [True, False])
def test_a_change_that_fails_puts_the_earlier_token_back(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    earlier: str | None,
    comes_back: bool,
) -> None:
    from omnigent.onboarding import secrets

    def fail(*args: Any, **_options: Any) -> None:
        raise OSError(f"no room for {_NEW} or {_EARLIER} in {args}")

    def writer() -> Any:
        if not comes_back:
            monkeypatch.setattr(secrets, "store_secret", fail)
            monkeypatch.setattr(secrets, "delete_secret", fail)
        return dict, fail

    if earlier:
        assert change.store_copilot_token(earlier) is None
    monkeypatch.setattr("omnigent.onboarding.harness_auth._config_writer", writer)
    caplog.set_level(logging.DEBUG)

    said = change.store_copilot_token(_NEW)

    lost = "" if comes_back else ", nor put the earlier one back (OSError)"
    assert said == f"could not store the token (OSError){lost}"
    assert secrets.load_secret("copilot") == (earlier if comes_back else _NEW)
    assert _NEW not in caplog.text and _EARLIER not in caplog.text


class _Keyring:
    """A credential store of the system that may refuse to be read, or only to be written."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, reads: bool, held: str | None) -> None:
        self.reads, self.held = reads, held
        monkeypatch.delenv("OMNIGENT_DISABLE_KEYRING")
        monkeypatch.setattr(keyring, "get_password", self._get)
        for name in ("set_password", "delete_password"):
            monkeypatch.setattr(keyring, name, self._refuse)

    def _get(self, _service: str, _name: str) -> str | None:
        return self.held if self.reads else self._refuse()

    def _refuse(self, *_args: str) -> None:
        raise keyring.errors.KeyringError("no backend")


def test_a_host_without_a_keyring_keeps_the_token_in_its_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _Keyring(monkeypatch, reads=False, held=None)
    for token in (_EARLIER, _NEW):
        assert change.store_copilot_token(token) is None
        assert resolve_copilot_github_token() == token


@pytest.mark.parametrize("held", [_EARLIER, None], ids=["replaces", "first"])
def test_a_token_that_the_keyring_refuses_is_not_called_stored(
    monkeypatch: pytest.MonkeyPatch, held: str | None
) -> None:
    from omnigent.onboarding import secrets

    _Keyring(monkeypatch, reads=True, held=held)
    assert change.store_copilot_token(_NEW) == "could not store the token (PermissionError)"
    assert secrets.load_secret("copilot") == held
    # A keyring that is locked later must not bring it up.
    assert secrets._read_secrets_file() == {}


@pytest.mark.parametrize(
    ("models", "earlier", "sdk", "stored"),
    [
        ([{"id": "auto"}], _EARLIER, True, True),
        ([], _EARLIER, True, False),
        (RuntimeError(f"403 for {_NEW}"), _EARLIER, True, False),
        # A first token replaces none, and without the SDK nothing can ask.
        ([], None, True, True),
        ([], _EARLIER, False, True),
    ],
    ids=["has-copilot", "no-models", "forbidden", "first", "no-sdk"],
)
def test_a_token_without_copilot_replaces_none(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    models: list[dict[str, str]] | Exception,
    earlier: str | None,
    sdk: bool,
    stored: bool,
) -> None:
    async def list_models(token: str, host: str | None) -> list[dict[str, str]]:
        assert (token, host) == (_NEW, None)
        logging.getLogger("copilot.client").warning("[CLI] refused %s", token)
        if isinstance(models, Exception):
            raise models
        return models

    if earlier:
        assert change.store_copilot_token(earlier) is None
    monkeypatch.setattr(_SDK_INSTALLED, lambda: sdk)
    monkeypatch.setattr("omnigent.inner.copilot_models._list_with_client", list_models)
    caplog.set_level(logging.DEBUG)

    said = change.store_copilot_token(_NEW)

    refused = "GitHub Copilot lists no models for the token, so nothing changed"
    assert said == (None if stored else refused)
    assert resolve_copilot_github_token() == (_NEW if stored else earlier)
    assert _NEW not in caplog.text


def test_a_token_that_cannot_be_stored_is_not_in_the_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(_name: str, value: str) -> None:
        raise OSError(f"no room for {value}")

    monkeypatch.setattr("omnigent.onboarding.secrets.store_secret", refuse)

    result = _make_host_process()._handle_store_secret(
        HostStoreSecretFrame(
            request_id="token", harness="copilot", kind="key", secret_value="github_pat_example"
        )
    )

    assert (result.status, result.error) == ("failed", "could not store the token (OSError)")
