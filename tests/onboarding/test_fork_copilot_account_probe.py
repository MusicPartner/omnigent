"""The Copilot account probe reports sign-in sources and BYOK providers, never a secret."""

from __future__ import annotations

import ctypes
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork import copilot_account_probe as probe
from omnigent.harness_accounts import normalize_harness_accounts
from omnigent.onboarding import harness_accounts

SECRET_TOKEN = "gho_example_oauth_value_0001"
SECRET_ENV_TOKEN = "ghp_example_env_value_0002"
SECRET_PROVIDER_KEY = "example-provider-key-0003"
SECRET_URL_KEY = "example-url-key-0004"


def _write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _sign_in_dir(xdg_home: Path) -> Path:
    return xdg_home / "github-copilot"


def _no_store(_name_filter: str) -> list[str]:
    return []


@pytest.fixture(autouse=True)
def _own_copilot_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reads the settings of the person running the tests."""
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path / "omnigent-home"))


def _used(providers: list[dict[str, str]]) -> list[str]:
    """The ids of the rows marked as the ones sessions sign in with."""
    return [row["id"] for row in providers if "used by sessions" in row["auth_type"].split(", ")]


def _account(
    *, environ: dict[str, str], home: Path, list_targets: probe.TargetLister = _no_store
) -> dict[str, Any]:
    return probe.copilot_account(environ=environ, home=home, list_targets=list_targets)


def test_apps_json_sign_in_names_the_account_and_never_the_token(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    _write_json(
        _sign_in_dir(xdg) / "apps.json",
        {"github.com:Iv1.example": {"user": "octo-cat", "oauth_token": SECRET_TOKEN}},
    )

    account = _account(environ={"XDG_CONFIG_HOME": str(xdg)}, home=tmp_path)

    assert account == {
        "kind": "providers",
        "providers": [
            {
                "id": "github:apps.json",
                "label": "GitHub account octo-cat",
                "auth_type": "apps.json",
            }
        ],
    }
    assert SECRET_TOKEN not in json.dumps(account)


def test_the_login_comes_from_the_entry_whose_token_passthrough_sends(tmp_path: Path) -> None:
    from omnigent.runner.copilot_github_token import find_copilot_sign_in

    xdg = tmp_path / "xdg"
    _write_json(
        _sign_in_dir(xdg) / "apps.json",
        {
            "github.com:Iv1.stale": {"user": "stale-login"},
            "github.com:Iv1.example": {"user": "octo-cat", "oauth_token": SECRET_TOKEN},
        },
    )
    environ = {"XDG_CONFIG_HOME": str(xdg)}

    providers = _account(environ=environ, home=tmp_path)["providers"]

    sign_in = find_copilot_sign_in(environ, home=tmp_path)
    assert sign_in is not None and sign_in.token == SECRET_TOKEN
    assert [row["label"] for row in providers] == ["GitHub account octo-cat"]


def test_hosts_json_is_used_when_apps_json_has_no_sign_in(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    _write_json(
        _sign_in_dir(xdg) / "hosts.json",
        {"github.com": {"user": "octo-cat", "oauth_token": SECRET_TOKEN}},
    )

    providers = _account(environ={"XDG_CONFIG_HOME": str(xdg)}, home=tmp_path)["providers"]

    assert providers == [
        {"id": "github:hosts.json", "label": "GitHub account octo-cat", "auth_type": "hosts.json"}
    ]


def test_a_sign_in_without_a_login_is_named_generically(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    _write_json(
        _sign_in_dir(xdg) / "apps.json",
        {"github.com:Iv1.example": {"oauth_token": SECRET_TOKEN}},
    )

    providers = _account(environ={"XDG_CONFIG_HOME": str(xdg)}, home=tmp_path)["providers"]

    assert providers == [
        {"id": "github:apps.json", "label": "GitHub sign-in", "auth_type": "apps.json"}
    ]


def test_other_hosts_and_unreadable_files_are_not_a_sign_in(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    _write_json(
        _sign_in_dir(xdg) / "apps.json",
        {"gitlab.com:Iv1.example": {"user": "octo-cat", "oauth_token": SECRET_TOKEN}},
    )
    (_sign_in_dir(xdg) / "hosts.json").write_text("{not json", encoding="utf-8")

    assert _account(environ={"XDG_CONFIG_HOME": str(xdg)}, home=tmp_path)["providers"] == []


def test_nothing_found_reports_no_providers(tmp_path: Path) -> None:
    assert _account(environ={}, home=tmp_path) == {"kind": "providers", "providers": []}


@pytest.mark.parametrize(
    "target",
    [
        "https://github.com:octo-cat.copilot-cli",
        "https://github.com:octo-cat:github.copilot-cli",
    ],
)
def test_store_target_names_the_login(target: str) -> None:
    assert probe._store_login(target) == "octo-cat"


@pytest.mark.parametrize(
    "target",
    [
        "https://github.com:.copilot-cli",
        "https://github.com:octo-cat.copilot-mcp-oauth",
        "copilot-language-server/oauth-token-key",
        "git:https://github.com",
        "https://gitlab.com:octo-cat.copilot-cli",
    ],
)
def test_store_targets_of_other_entries_are_not_a_sign_in(target: str) -> None:
    assert probe._store_login(target) is None


def test_credential_store_sign_ins_are_named_and_marked_as_not_for_passthrough(
    tmp_path: Path,
) -> None:
    listed: list[str] = []
    targets = [
        "https://github.com:octo-cat.copilot-cli",
        "https://github.com:octo-cat:github.copilot-cli",
        "https://github.com:other-user.copilot-cli",
        "https://github.com:other-user.copilot-cli",
        "git:https://github.com",
    ]

    def list_targets(name_filter: str) -> list[str]:
        listed.append(name_filter)
        return targets

    providers = _account(environ={}, home=tmp_path, list_targets=list_targets)["providers"]

    assert listed == ["https://github.com:*"]
    assert providers == [
        {
            "id": "github:credential-store:octo-cat",
            "label": "GitHub account octo-cat",
            "auth_type": "credential store, passthrough cannot use it",
        },
        {
            "id": "github:credential-store:other-user",
            "label": "GitHub account other-user",
            "auth_type": "credential store, passthrough cannot use it",
        },
    ]


_TWO_LOGINS = [
    "https://github.com:octo-cat.copilot-cli",
    "https://github.com:Other-User.copilot-cli",
]


def _two_logins(_name_filter: str) -> list[str]:
    return _TWO_LOGINS


def _last_used(tmp_path: Path, login: str, github: str = "github.com") -> None:
    home = tmp_path / "copilot-home"
    home.mkdir(exist_ok=True)
    _write_json(
        home / "config.json", {"lastLoggedInUser": {"host": f"https://{github}", "login": login}}
    )


def test_the_account_the_cli_used_last_is_listed_first_and_marked(tmp_path: Path) -> None:
    _last_used(tmp_path, "other-user")

    providers = _account(environ={}, home=tmp_path, list_targets=_two_logins)["providers"]

    assert [row["label"] for row in providers] == [
        "GitHub account Other-User",
        "GitHub account octo-cat",
    ]
    assert _used(providers) == ["github:credential-store:Other-User"]


@pytest.mark.parametrize(
    "last_used",
    [None, ("someone-else", "github.com"), ("octo-cat", "github.example.com")],
)
def test_no_row_is_marked_when_the_used_account_is_unknown(
    tmp_path: Path, last_used: tuple | None
) -> None:
    xdg = tmp_path / "xdg"
    _write_json(
        _sign_in_dir(xdg) / "apps.json",
        {"github.com:Iv1.example": {"user": "octo-cat", "oauth_token": SECRET_TOKEN}},
    )
    if last_used:
        _last_used(tmp_path, *last_used)

    providers = _account(
        environ={"XDG_CONFIG_HOME": str(xdg)}, home=tmp_path, list_targets=_two_logins
    )["providers"]

    assert len(providers) == 3
    assert _used(providers) == []


def test_a_token_variable_is_marked_instead_of_the_last_used_login(tmp_path: Path) -> None:
    _last_used(tmp_path, "octo-cat")

    providers = _account(
        environ={"GH_TOKEN": SECRET_ENV_TOKEN}, home=tmp_path, list_targets=_two_logins
    )["providers"]

    assert _used(providers) == ["github:env:GH_TOKEN"]


def test_the_mark_survives_the_server_side_normalization(tmp_path: Path) -> None:
    _last_used(tmp_path, "octo-cat")
    account = _account(environ={}, home=tmp_path, list_targets=_two_logins)

    stored = normalize_harness_accounts({"copilot": account})

    assert _used(stored["copilot"]["providers"]) == ["github:credential-store:octo-cat"]


@pytest.mark.parametrize(
    ("passthrough", "used"),
    [
        (None, ["github:credential-store:octo-cat"]),
        ("GH_TOKEN", ["github:env:GH_TOKEN"]),
    ],
)
def test_token_variables_are_read_from_the_environment_sessions_get(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, passthrough: str | None, used: list[str]
) -> None:
    _last_used(tmp_path, "octo-cat")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    for name in (
        "COPILOT_GITHUB_TOKEN",
        "GITHUB_TOKEN",
        "COPILOT_PROVIDERS_CONFIG",
        "COPILOT_PROVIDER_BASE_URL",
        "OMNIGENT_RUNNER_ENV_PASSTHROUGH",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GH_TOKEN", SECRET_ENV_TOKEN)
    if passthrough:
        monkeypatch.setenv("OMNIGENT_RUNNER_ENV_PASSTHROUGH", passthrough)

    providers = probe.copilot_account(home=tmp_path, list_targets=_two_logins)["providers"]

    assert _used(providers) == used
    assert any(row["id"] == "github:env:GH_TOKEN" for row in providers) is bool(passthrough)
    assert SECRET_ENV_TOKEN not in json.dumps(providers)


def test_a_credential_store_error_reads_as_no_sign_in(tmp_path: Path) -> None:
    def failing(_name_filter: str) -> list[str]:
        raise OSError(5, "access denied")

    assert _account(environ={}, home=tmp_path, list_targets=failing)["providers"] == []


def test_environment_token_is_flagged_and_the_first_variable_wins(tmp_path: Path) -> None:
    providers = _account(
        environ={
            "COPILOT_GITHUB_TOKEN": "",
            "GH_TOKEN": SECRET_ENV_TOKEN,
            "GITHUB_TOKEN": SECRET_ENV_TOKEN + "-second",
        },
        home=tmp_path,
    )["providers"]

    assert providers == [
        {
            "id": "github:env:GH_TOKEN",
            "label": "GitHub sign-in (GH_TOKEN)",
            "auth_type": "environment, passthrough cannot use it, used by sessions",
        }
    ]


def _providers_file_rows(data: Any, tmp_path: Path, environ: dict[str, str]) -> list[dict]:
    path = _write_json(tmp_path / "providers.json", data)
    return _account(environ={**environ, "COPILOT_PROVIDERS_CONFIG": str(path)}, home=tmp_path)[
        "providers"
    ]


_WORK_PROVIDER: dict[str, Any] = {
    "name": "work",
    "type": "openai",
    "baseUrl": "https://gateway.example.test:8443/v1/chat?key=q",
    "apiKey": SECRET_PROVIDER_KEY,
}
_LOCAL_PROVIDER: dict[str, Any] = {"type": "openai", "baseUrl": "http://local.example.test/v1"}


@pytest.mark.parametrize(
    "data",
    [
        [_WORK_PROVIDER, {**_LOCAL_PROVIDER, "name": "local"}],
        {"providers": [_WORK_PROVIDER, {**_LOCAL_PROVIDER, "name": "local"}]},
        {"work": _WORK_PROVIDER, "local": _LOCAL_PROVIDER},
    ],
    ids=["list", "providers-list", "name-keyed"],
)
def test_providers_json_shapes_report_name_type_host_and_key_presence(
    tmp_path: Path, data: Any
) -> None:
    rows = _providers_file_rows(data, tmp_path, {})

    assert rows == [
        {
            "id": "byok:work",
            "label": "work · openai · gateway.example.test",
            "auth_type": "api_key",
        },
        {
            "id": "byok:local",
            "label": "local · openai · local.example.test",
            "auth_type": "no_key",
        },
    ]


def test_a_bearer_token_provider_counts_as_having_a_key(tmp_path: Path) -> None:
    provider = {**_LOCAL_PROVIDER, "name": "gateway", "bearerToken": SECRET_PROVIDER_KEY}

    rows = _providers_file_rows({"providers": [provider], "models": []}, tmp_path, {})

    assert [row["auth_type"] for row in rows] == ["api_key"]
    assert SECRET_PROVIDER_KEY not in json.dumps(rows)


def test_providers_json_rows_carry_no_path_query_port_or_key(tmp_path: Path) -> None:
    rows = _providers_file_rows(
        {"providers": [{**_WORK_PROVIDER, "baseUrl": "https://gateway.example.test:8443/v1?k=x"}]},
        tmp_path,
        {},
    )
    dump = json.dumps(rows)

    assert "gateway.example.test" in dump
    assert "8443" not in dump
    assert "/v1" not in dump
    assert "?k=" not in dump
    assert SECRET_PROVIDER_KEY not in dump


def test_providers_json_is_read_from_the_copilot_home_unless_overridden(tmp_path: Path) -> None:
    copilot_home = tmp_path / "copilot-home"
    _write_json(copilot_home / "providers.json", [{"name": "home-provider"}])
    _write_json(tmp_path / "override.json", [{"name": "override-provider"}])

    from_home = _account(environ={"COPILOT_HOME": str(copilot_home)}, home=tmp_path)
    overridden = _account(
        environ={
            "COPILOT_HOME": str(copilot_home),
            "COPILOT_PROVIDERS_CONFIG": str(tmp_path / "override.json"),
        },
        home=tmp_path,
    )

    assert [row["label"] for row in from_home["providers"]] == ["home-provider"]
    assert [row["label"] for row in overridden["providers"]] == ["override-provider"]


def test_providers_json_defaults_to_the_dot_copilot_folder(tmp_path: Path) -> None:
    _write_json(tmp_path / ".copilot" / "providers.json", [{"name": "default-provider"}])

    rows = _account(environ={}, home=tmp_path)["providers"]

    assert [row["label"] for row in rows] == ["default-provider"]


def test_an_oversized_or_malformed_providers_file_is_ignored(tmp_path: Path) -> None:
    huge = tmp_path / "huge.json"
    huge.write_text('[{"name": "' + "x" * (probe._MAX_PROVIDERS_BYTES + 1) + '"}]')
    malformed = tmp_path / "malformed.json"
    malformed.write_text("[{", encoding="utf-8")

    assert _providers_file_rows([], tmp_path, {}) == []
    assert (
        _account(environ={"COPILOT_PROVIDERS_CONFIG": str(huge)}, home=tmp_path)["providers"] == []
    )
    assert (
        _account(environ={"COPILOT_PROVIDERS_CONFIG": str(malformed)}, home=tmp_path)["providers"]
        == []
    )


def test_provider_endpoint_variable_reports_only_its_host(tmp_path: Path) -> None:
    rows = _account(
        environ={
            "COPILOT_PROVIDER_BASE_URL": f"https://gw.example.test:9/x?key={SECRET_URL_KEY}",
        },
        home=tmp_path,
    )["providers"]

    assert rows == [
        {
            "id": "env:COPILOT_PROVIDER_BASE_URL",
            "label": "Environment endpoint · gw.example.test",
            "auth_type": "environment",
        }
    ]
    assert SECRET_URL_KEY not in json.dumps(rows)


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("gateway.example.test/v1", "gateway.example.test"),
        ("https://user:pass@gateway.example.test:443/v1?k=1", "gateway.example.test"),
        ("https://[bad", None),
        ("", None),
    ],
)
def test_host_of_keeps_only_the_host_name(url: str, host: str | None) -> None:
    assert probe._host_of(url) == host


def test_no_secret_value_appears_in_any_row(tmp_path: Path) -> None:
    xdg = tmp_path / "xdg"
    _write_json(
        _sign_in_dir(xdg) / "apps.json",
        {"github.com:Iv1.example": {"user": "octo-cat", "oauth_token": SECRET_TOKEN}},
    )
    _write_json(
        tmp_path / "providers.json",
        {"providers": [{**_WORK_PROVIDER, "apiKey": SECRET_PROVIDER_KEY}]},
    )
    account = probe.copilot_account(
        environ={
            "XDG_CONFIG_HOME": str(xdg),
            "GH_TOKEN": SECRET_ENV_TOKEN,
            "COPILOT_PROVIDERS_CONFIG": str(tmp_path / "providers.json"),
            "COPILOT_PROVIDER_BASE_URL": f"https://gw.example.test/?key={SECRET_URL_KEY}",
        },
        home=tmp_path,
        list_targets=lambda _filter: ["https://github.com:octo-cat.copilot-cli"],
    )

    dump = json.dumps(account)
    assert {row["id"] for row in account["providers"]} >= {"github:apps.json", "byok:work"}
    for secret in (SECRET_TOKEN, SECRET_ENV_TOKEN, SECRET_PROVIDER_KEY, SECRET_URL_KEY):
        assert secret not in dump


def test_the_probe_answers_both_copilot_keys_and_leaves_other_harnesses_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    for name in ("COPILOT_HOME", "COPILOT_PROVIDERS_CONFIG", "COPILOT_PROVIDER_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    for name in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(probe, "windows_credential_targets", _no_store)
    monkeypatch.setattr(harness_accounts.shutil, "which", lambda _name: None)

    assert harness_accounts.probe_harness_account("copilot") == {
        "kind": "providers",
        "providers": [],
    }
    assert harness_accounts.probe_harness_account("acp:copilot-cli") == {
        "kind": "providers",
        "providers": [],
    }
    assert harness_accounts.probe_harness_account("pi") is None


def test_the_host_probes_the_copilot_keys_and_the_onboarding_map_does_not() -> None:
    from omnigent.host import connect

    assert "copilot" in connect.HARNESS_ACCOUNT_KEYS
    assert "acp:copilot-cli" in connect.HARNESS_ACCOUNT_KEYS
    assert "copilot" not in harness_accounts.HARNESS_ACCOUNT_KEYS


@pytest.mark.skipif(sys.platform == "win32", reason="the non-Windows store is not read")
def test_credential_targets_are_empty_off_windows() -> None:
    assert probe.windows_credential_targets("https://github.com:*") == []


class _CredentialFunction:
    """A ctypes-style function object: records ``argtypes`` and runs a Python body instead."""

    def __init__(self, body: Any) -> None:
        self.body = body
        self.argtypes: Any = None
        self.restype: Any = None

    def __call__(self, *args: Any) -> Any:
        return self.body(self, *args)


class _FakeCredentialManager:
    """Stands in for advapi32. ``CredEnumerateW`` returns each name as a credential whose
    secret blob pointer is never dereferenced, so only names can come back."""

    def __init__(self, names: list[str], *, succeeds: bool = True) -> None:
        self.names = names
        self.succeeds = succeeds
        self.freed: list[int] = []
        self._keep: list[Any] = []
        self.CredEnumerateW = _CredentialFunction(self._enumerate)
        self.CredFree = _CredentialFunction(self._free)

    def _enumerate(self, function: _CredentialFunction, _filter: str, _flags: int, count, entries):
        if not self.succeeds:
            return 0
        # argtypes[3] is POINTER(entries type); walk down to the credential structure.
        entries_type = function.argtypes[3]._type_
        credential_type = entries_type._type_._type_
        credentials = [credential_type(TargetName=name) for name in self.names]
        pointers = (ctypes.POINTER(credential_type) * len(credentials))(
            *[ctypes.pointer(credential) for credential in credentials]
        )
        self._keep.extend([credentials, pointers])
        ctypes.c_void_p.from_address(ctypes.addressof(entries._obj)).value = ctypes.addressof(
            pointers
        )
        count._obj.value = len(credentials)
        return 1

    def _free(self, _function: _CredentialFunction, _pointer: object) -> None:
        self.freed.append(1)


def _install_fake_credential_manager(
    monkeypatch: pytest.MonkeyPatch, manager: _FakeCredentialManager, *, error: int = 0
) -> None:
    monkeypatch.setattr(probe.sys, "platform", "win32")
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda _name, use_last_error=False: manager, raising=False
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: error, raising=False)


_GITHUB_TARGETS = [
    "https://github.com:octo-cat.copilot-cli",
    "https://github.com:second-login.copilot-cli",
]


def test_windows_credential_targets_lists_names_only(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = _FakeCredentialManager(_GITHUB_TARGETS)
    _install_fake_credential_manager(monkeypatch, manager)

    assert probe.windows_credential_targets("https://github.com:*") == _GITHUB_TARGETS
    assert len(manager.freed) == 1


def test_an_empty_credential_store_lists_no_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = _FakeCredentialManager([], succeeds=False)
    # ERROR_NOT_FOUND (1168): the store has no entries matching the filter.
    _install_fake_credential_manager(monkeypatch, manager, error=1168)

    assert probe.windows_credential_targets("https://github.com:*") == []


def test_other_credential_store_errors_are_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = _FakeCredentialManager([], succeeds=False)
    # ERROR_ACCESS_DENIED (5).
    _install_fake_credential_manager(monkeypatch, manager, error=5)

    with pytest.raises(OSError):
        probe.windows_credential_targets("https://github.com:*")


def test_long_provider_name_type_and_login_are_clipped(tmp_path: Path) -> None:
    long_name = "n" * 300
    long_type = "t" * 300
    long_login = "u" * 300
    xdg = tmp_path / "xdg"
    _write_json(
        _sign_in_dir(xdg) / "apps.json",
        {f"github.com:{long_login}": {"user": long_login, "oauth_token": SECRET_TOKEN}},
    )
    _write_json(
        tmp_path / ".copilot" / "providers.json",
        [{"name": long_name, "type": long_type, "baseUrl": "https://provider.example.test"}],
    )
    rows = _account(
        environ={"XDG_CONFIG_HOME": str(xdg)}, home=tmp_path, list_targets=lambda _f: []
    )["providers"]

    labels = [row["label"] for row in rows]
    assert f"GitHub account {'u' * 61}..." in labels
    byok = next(row["label"] for row in rows if row["id"].startswith("byok:"))
    assert byok.startswith(f"{'n' * 61}... · {'t' * 61}...")
    assert all(len(label) < 200 for label in labels)
    assert SECRET_TOKEN not in json.dumps(rows)


def _copilot_setting(tmp_path: Path, **block: str) -> None:
    home = tmp_path / "omnigent-home"
    home.mkdir(exist_ok=True)
    _write_json(home / "config.yaml", {"copilot": block})


@pytest.mark.parametrize(
    ("block", "environ", "source"),
    [
        ({"github_token": SECRET_TOKEN}, {}, "in the config file"),
        ({"github_token_ref": "keychain:copilot"}, {}, "in the secret store"),
        ({"github_token_ref": "keychain:absent"}, {}, None),
        (
            {"github_token_ref": "env:EXAMPLE_TOKEN"},
            {"EXAMPLE_TOKEN": SECRET_TOKEN},
            "from an environment variable",
        ),
        ({"github_token_ref": "env:EXAMPLE_TOKEN"}, {}, None),
        (
            {"github_token": "${EXAMPLE_TOKEN}"},
            {"EXAMPLE_TOKEN": SECRET_TOKEN},
            "in the config file",
        ),
        ({"github_token": "$EXAMPLE_TOKEN"}, {}, None),
        ({}, {}, None),
    ],
)
def test_a_stored_setup_token_reports_only_how_it_is_stored(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    block: dict[str, str],
    environ: dict[str, str],
    source: str | None,
) -> None:
    from omnigent.onboarding import secrets

    monkeypatch.setattr(
        secrets, "load_secret", lambda name: SECRET_TOKEN if name == "copilot" else None
    )
    _copilot_setting(tmp_path, **block)
    caplog.set_level("DEBUG")

    account = probe.copilot_account(
        environ=environ, home=tmp_path, list_targets=_no_store, without_terminal=True
    )
    # What the server stores and answers to the web.
    answered = normalize_harness_accounts({"copilot": account})

    assert account["providers"] == (
        []
        if source is None
        else [
            {
                "id": "github:setup-token",
                "label": "GitHub token set in omnigent's config file"
                if source == "in the config file"
                else "GitHub token stored by omnigent setup",
                "auth_type": f"{source}, used by sessions",
            }
        ]
    )
    for text in (json.dumps(account), json.dumps(answered), caplog.text):
        assert SECRET_TOKEN not in text
        assert "EXAMPLE_TOKEN" not in text


def test_both_copilot_accounts_report_the_setup_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("USERPROFILE", "HOME", "XDG_CONFIG_HOME", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(probe, "windows_credential_targets", _no_store)
    _copilot_setting(tmp_path, github_token=SECRET_TOKEN)

    for harness in ("copilot", "acp:copilot-cli"):
        account = harness_accounts.probe_harness_account(harness)
        assert _used(account["providers"]) == ["github:setup-token"]


class _StoreError(Exception):
    """A credential store's own error type, such as ``pywintypes.error``."""


def test_a_credential_store_error_keeps_every_other_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from omnigent.onboarding import secrets

    def failing(_name: str) -> str:
        raise _StoreError(1312, SECRET_TOKEN)

    monkeypatch.setattr(secrets, "load_secret", failing)
    _copilot_setting(tmp_path, github_token_ref="keychain:copilot")
    caplog.set_level("DEBUG")

    providers = probe.copilot_account(
        environ={}, home=tmp_path, list_targets=_two_logins, without_terminal=True
    )["providers"]

    assert [row["id"] for row in providers] == [
        "github:credential-store:octo-cat",
        "github:credential-store:Other-User",
    ]
    assert "_StoreError" in caplog.text
    assert SECRET_TOKEN not in caplog.text


def _without_terminal(tmp_path: Path, environ: dict[str, str]) -> list[dict[str, str]]:
    return probe.copilot_account(
        environ=environ, home=tmp_path, list_targets=_two_logins, without_terminal=True
    )["providers"]


def _not_taken(providers: list[dict[str, str]]) -> list[str]:
    return [
        row["id"] for row in providers if "not without a terminal" in row["auth_type"].split(", ")
    ]


@pytest.mark.parametrize("backend", ["provider", "databricks"])
@pytest.mark.parametrize(
    ("block", "environ", "marked"),
    [
        ({}, {}, "github:credential-store:octo-cat"),
        ({}, {"GH_TOKEN": SECRET_ENV_TOKEN}, "github:env:GH_TOKEN"),
        ({"github_token": SECRET_TOKEN}, {"GH_TOKEN": SECRET_ENV_TOKEN}, "github:setup-token"),
    ],
)
def test_a_model_provider_backend_uses_no_github_sign_in_without_a_terminal(
    tmp_path: Path, backend: str, block: dict[str, str], environ: dict[str, str], marked: str
) -> None:
    _last_used(tmp_path, "octo-cat")
    _copilot_setting(tmp_path, backend=backend, **block)

    providers = _without_terminal(tmp_path, environ)

    assert _not_taken(providers) == [marked]
    # The terminal keeps its mark.
    assert _used(providers) == [marked]


@pytest.mark.parametrize(
    ("github_host", "environ", "used"),
    [
        ("github.example.com", {}, []),
        (None, {"COPILOT_GH_HOST": "github.example.com"}, []),
        ("https://GitHub.com/", {}, ["github:credential-store:octo-cat"]),
        # The configured host is the one sessions get.
        (
            "github.com",
            {"COPILOT_GH_HOST": "github.example.com"},
            ["github:credential-store:octo-cat"],
        ),
        # A token variable is the token for whichever host is configured.
        ("github.example.com", {"GH_TOKEN": SECRET_ENV_TOKEN}, ["github:env:GH_TOKEN"]),
    ],
)
def test_an_enterprise_host_does_not_take_the_github_com_login(
    tmp_path: Path, github_host: str | None, environ: dict[str, str], used: list[str]
) -> None:
    _last_used(tmp_path, "octo-cat")
    if github_host:
        _copilot_setting(tmp_path, github_host=github_host)

    assert _used(_without_terminal(tmp_path, environ)) == used
    terminal = _account(environ=environ, home=tmp_path, list_targets=_two_logins)
    assert _used(terminal["providers"]) == used


@pytest.mark.parametrize(
    ("block", "environ", "setup"),
    [
        ({"github_token_ref": "env:GH_TOKEN"}, {}, []),
        ({"github_token": "$GH_TOKEN"}, {}, []),
        # Another variable than the listed one is another token.
        (
            {"github_token_ref": "env:GITHUB_TOKEN"},
            {"GITHUB_TOKEN": SECRET_TOKEN},
            ["github:setup-token"],
        ),
    ],
)
def test_a_stored_reference_to_the_listed_variable_is_not_a_second_account(
    tmp_path: Path, block: dict[str, str], environ: dict[str, str], setup: list[str]
) -> None:
    _copilot_setting(tmp_path, **block)

    providers = _without_terminal(tmp_path, {"GH_TOKEN": SECRET_ENV_TOKEN, **environ})

    assert [row["id"] for row in providers if row["id"] == "github:setup-token"] == setup
    assert _used(providers) == (setup or ["github:env:GH_TOKEN"])


# The web reads words out of these rows, so its test reads the same list.
_SHARED_CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).parents[2] / "web/src/lib/forkCopilotAccountRows.json").read_text("utf-8")
)


@pytest.mark.parametrize("case", _SHARED_CASES, ids=lambda case: case["name"])
def test_the_host_sends_the_rows_the_web_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: dict[str, Any]
) -> None:
    from omnigent.onboarding import copilot_refused_token

    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))
    if mark := copilot_refused_token.token_mark(case.get("refusedToken")):
        monkeypatch.setenv("EXAMPLE_TOKEN", case["refusedToken"])
        copilot_refused_token.note_refusal(mark)
    xdg = tmp_path / "xdg"
    if sign_in := case.get("signInFile"):
        _write_json(
            _sign_in_dir(xdg) / sign_in["file"],
            {"github.com": {"user": sign_in["login"], "oauth_token": SECRET_TOKEN}},
        )
    if last_used := case.get("lastUsed"):
        _last_used(tmp_path, last_used)
    if settings := case.get("settings"):
        _copilot_setting(tmp_path, **settings)
    environ = {"XDG_CONFIG_HOME": str(xdg), **case.get("environ", {})}
    if providers := case.get("providers"):
        path = _write_json(tmp_path / "providers.json", providers)
        environ["COPILOT_PROVIDERS_CONFIG"] = str(path)
    targets = [f"https://github.com:{login}.copilot-cli" for login in case["storeLogins"]]

    account = probe.copilot_account(
        environ=environ,
        home=tmp_path,
        list_targets=lambda _filter: targets,
        without_terminal=case.get("withoutTerminal", False),
    )

    assert account["providers"] == case["rows"]
