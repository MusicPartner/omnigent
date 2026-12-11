"""Fork-owned Azure DevOps Server descriptor tests."""

from __future__ import annotations

import pytest

from omnigent.git_providers import (
    EnvInstances,
)
from omnigent.git_providers.azure_devops import (
    PROVIDER,
)
from tests.git_providers.test_azure_devops_descriptor import (  # noqa: F401
    isolated_registry,
)


def test_configured_hosts_are_claimed_as_server_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNIGENT_FEATURES", "azure_devops_server")
    monkeypatch.setenv(
        "OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS", "ado.example.test, Other.Example.Test"
    )

    assert PROVIDER.matches_host("ADO.example.test", EnvInstances())
    assert PROVIDER.matches_host("other.example.test", EnvInstances())
    assert not PROVIDER.matches_host("git.example.test", EnvInstances())
    assert PROVIDER.matches_host("dev.azure.com", EnvInstances())
    # A Server remote needs a collection segment; the Services layout does not parse there.
    remote = "https://ado.example.test/coll/project/_git/repo"
    parsed = PROVIDER.parse_remote_url(remote, EnvInstances())
    assert parsed is not None and parsed.host == "ado.example.test"
    assert PROVIDER.parse_pr_url(f"{remote}/pullrequest/42", EnvInstances()) is not None
