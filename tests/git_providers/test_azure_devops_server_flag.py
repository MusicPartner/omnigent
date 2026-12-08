"""The ``azure_devops_server`` release flag gates configured Azure DevOps Server hosts."""

from __future__ import annotations

from collections.abc import Iterator
from importlib import metadata

import pytest

from omnigent.git_providers import EnvInstances, reset_for_tests, resolve_pr_url, resolve_remote
from omnigent.git_providers.azure_devops import (
    PROVIDER,
    parse_azure_devops_pr_url,
    parse_azure_devops_remote,
)
from omnigent.git_providers.azure_devops_server import (
    ServerHost,
    server_hosts,
    server_support_enabled,
)
from omnigent.runner.git_providers.azure_devops import _reference_repo
from omnigent.runner.git_providers.azure_devops_observer import pr_from_object
from omnigent.runner.session_prs import PullRequestRef

HOSTS_ENV = "OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS"
SERVER_REMOTE = "https://devops.example.com/tfs/Coll/Proj/_git/Repo"
SERVER_PR = f"{SERVER_REMOTE}/pullrequest/7"
SERVICES_REMOTE = "https://dev.azure.com/org/project/_git/repo"
SERVICES_PR = f"{SERVICES_REMOTE}/pullrequest/42"
SERVER_OBJECT = {
    "pullRequestId": 7,
    "repository": {"webUrl": SERVER_REMOTE},
}


@pytest.fixture(autouse=True)
def configured_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Configure one Server host and leave the feature at its default."""
    monkeypatch.setattr(metadata, "entry_points", lambda **_: ())
    monkeypatch.setenv(HOSTS_ENV, "devops.example.com/tfs")
    monkeypatch.delenv("OMNIGENT_FEATURES", raising=False)
    reset_for_tests()
    yield
    reset_for_tests()


@pytest.fixture
def flag_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNIGENT_FEATURES", "azure_devops_server")


def test_flag_defaults_off_and_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert not server_support_enabled()
    monkeypatch.setenv("OMNIGENT_FEATURES", "azure_devops_server")
    assert server_support_enabled()
    monkeypatch.setenv("OMNIGENT_FEATURES", "azure_devops_server,-azure_devops_server")
    assert not server_support_enabled()


def test_server_hosts_are_ignored_while_off_and_listed_while_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert server_hosts(EnvInstances()) == ()
    monkeypatch.setenv("OMNIGENT_FEATURES", "azure_devops_server")
    assert server_hosts(EnvInstances()) == (ServerHost("devops.example.com", "tfs"),)


def test_without_configured_hosts_the_flag_is_not_even_resolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(HOSTS_ENV)
    monkeypatch.setenv("OMNIGENT_FEATURES", "not_a_feature")
    assert server_hosts(EnvInstances()) == ()


def test_off_a_configured_server_is_unrecognised_by_the_server_side_parsers() -> None:
    instances = EnvInstances()
    assert not PROVIDER.matches_host("devops.example.com", instances)
    assert parse_azure_devops_remote(SERVER_REMOTE, instances) is None
    assert parse_azure_devops_pr_url(SERVER_PR, instances) is None
    assert resolve_pr_url(SERVER_PR) is None


@pytest.mark.usefixtures("flag_on")
def test_on_a_configured_server_is_recognised_by_the_server_side_parsers() -> None:
    instances = EnvInstances()
    assert PROVIDER.matches_host("devops.example.com", instances)
    assert parse_azure_devops_remote(SERVER_REMOTE, instances) is not None
    assert parse_azure_devops_pr_url(SERVER_PR, instances) is not None
    pr = resolve_pr_url(SERVER_PR)
    assert pr is not None and pr.host == "devops.example.com"


@pytest.mark.parametrize("flag", [False, True])
def test_services_urls_resolve_the_same_with_the_flag_off_or_on(
    flag: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    if flag:
        monkeypatch.setenv("OMNIGENT_FEATURES", "azure_devops_server")
    remote = resolve_remote(SERVICES_REMOTE)
    assert (remote.host, remote.repository) == ("dev.azure.com", "org/project/repo")
    pr = resolve_pr_url(SERVICES_PR)
    assert pr is not None
    assert (pr.host, pr.repository, pr.url) == ("dev.azure.com", "org/project/repo", SERVICES_PR)


def test_off_the_runner_observer_and_provider_ignore_a_configured_server() -> None:
    assert pr_from_object(SERVER_OBJECT) is None
    reference = PullRequestRef(
        host="devops.example.com", repository="coll/proj/repo", number=7, url=SERVER_PR.lower()
    )
    assert _reference_repo(reference) is None


@pytest.mark.usefixtures("flag_on")
def test_on_the_runner_observer_and_provider_read_a_configured_server() -> None:
    pr = pr_from_object(SERVER_OBJECT)
    assert pr is not None and pr.host == "devops.example.com"
    reference = PullRequestRef(
        host="devops.example.com", repository="coll/proj/repo", number=7, url=SERVER_PR.lower()
    )
    repo = _reference_repo(reference)
    assert repo is not None and repo.base_url == "https://devops.example.com/tfs"


@pytest.mark.parametrize("flag", [False, True])
def test_the_runner_reads_services_pull_requests_with_the_flag_off_or_on(
    flag: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    if flag:
        monkeypatch.setenv("OMNIGENT_FEATURES", "azure_devops_server")
    pr = pr_from_object(
        {"pullRequestId": 42, "repository": {"webUrl": SERVICES_REMOTE}},
    )
    assert pr is not None and pr.url == SERVICES_PR
    reference = PullRequestRef(
        host="dev.azure.com", repository="org/project/repo", number=42, url=SERVICES_PR
    )
    assert _reference_repo(reference) is not None
