"""The PAT ``az devops login`` stored comes first, only for its organization or allowed hosts."""

from __future__ import annotations

import logging
import sys
from collections.abc import Iterator
from importlib import metadata

import keyring
import pytest
from keyring.backend import KeyringBackend
from keyring.errors import KeyringError

from omnigent._fork import patches
from omnigent.git_providers import reset_for_tests
from omnigent.git_providers.azure_devops import AzureRepo
from omnigent.git_providers.azure_devops_server_config import STAMP_ENV_VAR
from omnigent.runner import azure_devops_cli_login, azure_devops_client
from omnigent.runner.azure_devops_cli_login import (
    normalize_url_for_key,
    organization_url,
    resolve_server_token,
)
from omnigent.runner.azure_devops_client import AzureToken
from omnigent.runner.git_providers import azure_devops as provider

patches.install()

USERNAME = "Personal Access Token"
DEFAULT = "azdevops-cli: default"
SERVICES_REPO = AzureRepo("Org", "Project", "repo")
SERVER_REPO = AzureRepo("Coll", "Proj", "Repo", "https://devops.example.com/tfs")
# A Server this machine does not list (only the Omnigent server could name it).
STAMPED_REPO = AzureRepo("Coll", "Proj", "Repo", "https://stamped.example.com")


class FakeKeyring(KeyringBackend):
    """In-memory credential store that records each lookup."""

    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.entries: dict[tuple[str, str], str] = {}
        self.lookups: list[str] = []
        self.error: Exception | None = None

    def get_password(self, service: str, username: str) -> str | None:
        self.lookups.append(service)
        if self.error is not None:
            raise self.error
        return self.entries.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.entries[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.entries.pop((service, username), None)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeKeyring]:
    """A fake keyring, the feature on, one listed Server, and no other ambient credential."""
    monkeypatch.setattr(metadata, "entry_points", lambda **_: ())
    monkeypatch.setenv("OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS", "devops.example.com/tfs")
    monkeypatch.setenv("OMNIGENT_FEATURES", "azure_devops_server")
    monkeypatch.delenv(STAMP_ENV_VAR, raising=False)
    for name in ("AZURE_DEVOPS_EXT_PAT", "OMNIGENT_AZURE_DEVOPS_SERVER_PAT"):
        monkeypatch.delenv(name, raising=False)
    # Never read a token file or run az on the test machine.
    monkeypatch.setattr(azure_devops_client, "_token_from_file", lambda: None)
    monkeypatch.setattr(azure_devops_client, "_cached_az_token", lambda: None)
    reset_for_tests()
    previous = keyring.get_keyring()
    fake = FakeKeyring()
    keyring.set_keyring(fake)
    yield fake
    keyring.set_keyring(previous)
    reset_for_tests()


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://dev.azure.com/Org", "https://dev.azure.com/org"),
        ("https://dev.azure.com/Org/", "https://dev.azure.com/org"),
        ("https://dev.azure.com/Org/Project", "https://dev.azure.com/org"),
        ("https://Org.VisualStudio.com", "https://org.visualstudio.com"),
        ("https://org.visualstudio.com/DefaultCollection/", "https://org.visualstudio.com"),
        ("https://devops.example.com/tfs/DefaultCollection", "https://devops.example.com/tfs"),
        ("https://Devops.Example.com:8443/Coll", "https://devops.example.com:8443/coll"),
        ("https://devops.example.com", "https://devops.example.com"),
    ],
)
def test_keys_match_the_extension_normalization(url: str, key: str) -> None:
    assert normalize_url_for_key(url) == key


def test_organization_url_names_the_services_org_or_the_server_collection() -> None:
    assert organization_url(SERVICES_REPO) == "https://dev.azure.com/Org"
    assert organization_url(SERVER_REPO) == "https://devops.example.com/tfs/Coll"


def test_the_organization_pat_comes_before_every_other_source(
    store: FakeKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_EXT_PAT", "env")
    store.set_password("azdevops-cli:https://dev.azure.com/org", USERNAME, "org-pat")
    store.set_password(DEFAULT, USERNAME, "default-pat")
    assert provider._token(SERVICES_REPO) == AzureToken("org-pat", "pat")
    # Another organization's PAT is never sent; the default applies on dev.azure.com.
    other = AzureRepo("Other", "Project", "repo")
    assert provider._token(other) == AzureToken("default-pat", "pat")
    assert provider._token(None) == AzureToken("default-pat", "pat")


def test_without_a_stored_pat_the_existing_sources_apply_in_order(
    store: FakeKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert provider._token(SERVICES_REPO) is None
    monkeypatch.setenv("AZURE_DEVOPS_EXT_PAT", "env")
    assert provider._token(SERVICES_REPO) == AzureToken("env", "pat")
    assert store.lookups == ["azdevops-cli:https://dev.azure.com/org", DEFAULT] * 2


def test_server_pats_go_only_to_their_origin_or_a_host_this_machine_lists(
    store: FakeKeyring,
) -> None:
    store.set_password(DEFAULT, USERNAME, "default-pat")
    assert provider._token(SERVER_REPO) == AzureToken("default-pat", "pat")
    # A host only the Omnigent server listed never receives the default PAT.
    assert provider._token(STAMPED_REPO) is None
    store.set_password("azdevops-cli:https://stamped.example.com/coll", USERNAME, "coll-pat")
    assert provider._token(STAMPED_REPO) == AzureToken("coll-pat", "pat")
    store.set_password("azdevops-cli:https://devops.example.com/tfs", USERNAME, "tfs-pat")
    assert provider._token(SERVER_REPO) == AzureToken("tfs-pat", "pat")


def test_the_store_is_not_read_while_the_feature_is_off(
    store: FakeKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIGENT_FEATURES", "-azure_devops_server")
    monkeypatch.setenv("AZURE_DEVOPS_EXT_PAT", "env")
    store.set_password(DEFAULT, USERNAME, "default-pat")
    assert provider._token(SERVICES_REPO) == AzureToken("env", "pat")
    assert store.lookups == []


def test_a_missing_keyring_falls_through_to_the_existing_sources(
    store: FakeKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_DEVOPS_EXT_PAT", "env")
    monkeypatch.setitem(sys.modules, "keyring", None)
    assert provider._token(SERVICES_REPO) == AzureToken("env", "pat")


def test_a_failing_backend_falls_through_and_the_value_stays_out_of_logs(
    store: FakeKeyring, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("AZURE_DEVOPS_EXT_PAT", "env")
    store.error = KeyringError("backend said stored-secret-value")
    assert provider._token(SERVICES_REPO) == AzureToken("env", "pat")
    assert "KeyringError" in caplog.text
    assert "stored-secret-value" not in caplog.text

    store.error = None
    store.set_password(DEFAULT, USERNAME, "stored-secret-value")
    token = provider._token(SERVICES_REPO)
    assert token == AzureToken("stored-secret-value", "pat")
    assert "stored-secret-value" not in repr(token)
    assert "stored-secret-value" not in caplog.text


def test_the_server_only_pat_is_a_deprecated_last_fallback(
    store: FakeKeyring, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    azure_devops_cli_login._warn_server_pat_deprecated.cache_clear()
    monkeypatch.setenv("OMNIGENT_AZURE_DEVOPS_SERVER_PAT", "server-secret")
    with caplog.at_level(logging.WARNING):
        assert resolve_server_token("stamped.example.com") == AzureToken("server-secret", "pat")
        assert resolve_server_token("stamped.example.com") == AzureToken("server-secret", "pat")
    warnings = [r for r in caplog.records if "OMNIGENT_AZURE_DEVOPS_SERVER_PAT" in r.message]
    assert len(warnings) == 1
    assert "az devops login" in warnings[0].message
    assert "server-secret" not in caplog.text
    # A stored az devops login PAT wins over it.
    store.set_password("azdevops-cli:https://stamped.example.com/coll", USERNAME, "coll-pat")
    assert provider._token(STAMPED_REPO) == AzureToken("coll-pat", "pat")
