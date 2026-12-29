"""Azure DevOps Server: configured hosts, URL identity, client, observer, Services parity."""

from __future__ import annotations

import shlex
from collections.abc import Iterator
from importlib import metadata

import httpx
import pytest

from omnigent.git_providers import EnvInstances, reset_for_tests, resolve_pr_url, resolve_remote
from omnigent.git_providers.azure_devops import (
    PROVIDER,
    AzureRepo,
    parse_azure_devops_pr_url,
    parse_azure_devops_remote,
    repo_pr_url,
)
from omnigent.git_providers.azure_devops_server import (
    ServerHost,
    find_server,
    parse_server_entry,
    pr_url,
    repo_from_segments,
    server_hosts,
)
from omnigent.git_providers.azure_devops_server_config import STAMP_ENV_VAR
from omnigent.runner.azure_devops_cli_login import resolve_server_token
from omnigent.runner.azure_devops_client import AzureDevOpsClient, AzureDevOpsError, AzureToken
from omnigent.runner.git_providers import ShellSegment
from omnigent.runner.git_providers.azure_devops_observer import pr_from_object, shell_pr_operations

HOSTS_ENV = "OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS"
HTTPS_REMOTE = "https://devops.example.com/tfs/Coll/Proj/_git/Repo"
PR_URL = "https://devops.example.com/tfs/Coll/Proj/_git/Repo/pullrequest/7"
CANONICAL = "https://devops.example.com/tfs/coll/proj/_git/repo/pullrequest/7"
SERVICES_REMOTE = "https://dev.azure.com/org/project/_git/repo"
SERVICES_PR = "https://dev.azure.com/org/project/_git/repo/pullrequest/42"


@pytest.fixture(autouse=True)
def configured(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Configure one Server with a /tfs prefix and no ambient plugins."""
    monkeypatch.setattr(metadata, "entry_points", lambda **_: ())
    monkeypatch.setenv(HOSTS_ENV, "devops.example.com/tfs")
    monkeypatch.delenv("AZURE_DEVOPS_EXT_PAT", raising=False)
    # A launch stamp from the surrounding server must not add hosts.
    monkeypatch.delenv(STAMP_ENV_VAR, raising=False)
    reset_for_tests()
    yield
    reset_for_tests()


SERVER = ServerHost("devops.example.com", "tfs")


def test_parse_server_entry_reads_port_prefix_and_version() -> None:
    assert parse_server_entry("Devops.Example.com:8443/TFS/@7.0") == ServerHost(
        "devops.example.com:8443", "tfs", "7.0"
    )
    assert parse_server_entry("devops.example.com") == ServerHost("devops.example.com")


@pytest.mark.parametrize(
    "entry",
    ["", "dev.azure.com", "ssh.dev.azure.com", "bad host", "h.example.com@x", "h.example.com/a b"],
)
def test_parse_server_entry_rejects_invalid_or_services_hosts(entry: str) -> None:
    assert parse_server_entry(entry) is None


def test_server_host_properties() -> None:
    server = ServerHost("devops.example.com:8443", "tfs")
    assert server.hostname == "devops.example.com"
    assert server.base_url == "https://devops.example.com:8443/tfs"
    assert ServerHost("devops.example.com").base_url == "https://devops.example.com"


def test_find_server_matches_authority_and_unique_bare_host() -> None:
    servers = (ServerHost("a.example.com:8443"), ServerHost("b.example.com"))
    assert find_server(servers, "A.example.com:8443") == servers[0]
    assert find_server(servers, "a.example.com") == servers[0]
    assert find_server((*servers, ServerHost("a.example.com:9443")), "a.example.com") is None
    assert find_server(servers, "c.example.com") is None


def test_repo_from_segments_handles_prefix_and_default_repo() -> None:
    assert repo_from_segments(SERVER, ["tfs", "C", "P", "_git", "R"]) == ("C", "P", "R")
    assert repo_from_segments(SERVER, ["TFS", "C", "_git", "P"]) == ("C", "P", "P")
    assert repo_from_segments(SERVER, ["C", "P", "_git", "R"]) is None
    assert repo_from_segments(ServerHost("h"), ["C", "P", "_git", "R"]) == ("C", "P", "R")
    assert repo_from_segments(SERVER, ["tfs", "C", "P", "R"]) is None


def test_pr_url_is_lowercased_and_encoded() -> None:
    assert pr_url("https://h.example.com/tfs", "C", "My P", "R", 3) == (
        "https://h.example.com/tfs/c/my%20p/_git/r/pullrequest/3"
    )


def test_server_hosts_reads_environment() -> None:
    assert server_hosts(EnvInstances()) == (SERVER,)


@pytest.mark.parametrize(
    "url",
    [
        HTTPS_REMOTE,
        HTTPS_REMOTE + ".git",
        "https://user@devops.example.com/tfs/Coll/Proj/_git/Repo",
        "ssh://git@devops.example.com:22/tfs/Coll/Proj/_git/Repo",
    ],
)
def test_server_remotes_parse_to_collection_project_repo(url: str) -> None:
    repo = parse_azure_devops_remote(url, EnvInstances())
    assert repo == AzureRepo("Coll", "Proj", "Repo", "https://devops.example.com/tfs")
    assert repo is not None


def test_server_remote_with_port_and_no_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(HOSTS_ENV, "devops.example.com:8443")
    repo = parse_azure_devops_remote(
        "https://devops.example.com:8443/Coll/Proj/_git/Repo", EnvInstances()
    )
    assert repo == AzureRepo("Coll", "Proj", "Repo", "https://devops.example.com:8443")
    ssh = parse_azure_devops_remote(
        "ssh://devops.example.com:22/Coll/Proj/_git/Repo", EnvInstances()
    )
    assert ssh == repo


@pytest.mark.parametrize(
    "url",
    [
        "https://other.example.com/tfs/Coll/Proj/_git/Repo",
        "https://devops.example.com:9999/tfs/Coll/Proj/_git/Repo",
        "https://devops.example.com/Coll/Proj/_git/Repo",
        "http://devops.example.com/tfs/Coll/Proj/_git/Repo",
        "https://devops.example.com/tfs/Coll/Proj/_git/Repo?x=1",
        "https://devops.example.com/tfs/Coll/../_git/Repo",
    ],
)
def test_unconfigured_or_malformed_server_remotes_are_rejected(url: str) -> None:
    assert parse_azure_devops_remote(url, EnvInstances()) is None


def test_server_remote_is_ignored_without_instances() -> None:
    assert parse_azure_devops_remote(HTTPS_REMOTE) is None


def test_default_repository_form() -> None:
    repo = parse_azure_devops_remote(
        "https://devops.example.com/tfs/Coll/_git/Proj", EnvInstances()
    )
    assert repo == AzureRepo("Coll", "Proj", "Proj", "https://devops.example.com/tfs")


def test_repo_pr_url_for_server_and_services() -> None:
    assert repo_pr_url(AzureRepo("Coll", "Proj", "Repo", SERVER.base_url), 7) == CANONICAL
    assert repo_pr_url(AzureRepo("Org", "Project", "Repo"), 42) == SERVICES_PR


def test_provider_resolves_server_remote_and_pr() -> None:
    remote = resolve_remote(HTTPS_REMOTE)
    assert (remote.provider, remote.host, remote.repository) == (
        "azure_devops",
        "devops.example.com",
        "Coll/Proj/Repo",
    )
    pr = resolve_pr_url(PR_URL + "?_a=files#x")
    assert pr is not None
    assert (pr.host, pr.repository, pr.number, pr.url) == (
        "devops.example.com",
        "coll/proj/repo",
        7,
        CANONICAL,
    )


def test_provider_matches_configured_host_only(monkeypatch: pytest.MonkeyPatch) -> None:
    instances = EnvInstances()
    assert PROVIDER.matches_host("devops.example.com", instances)
    assert not PROVIDER.matches_host("other.example.com", instances)
    monkeypatch.setenv(HOSTS_ENV, "devops.example.com:8443")
    assert PROVIDER.matches_host("devops.example.com:8443", EnvInstances())


def test_server_pr_url_with_credentials_or_unconfigured_port_is_rejected() -> None:
    instances = EnvInstances()
    assert parse_azure_devops_pr_url(PR_URL.replace("//", "//u@"), instances) is None
    assert parse_azure_devops_pr_url(PR_URL.replace(".com", ".com:9999"), instances) is None
    assert parse_azure_devops_pr_url(PR_URL + "x", instances) is None


# --- Services parity -------------------------------------------------------------------


def test_services_output_is_unchanged_with_a_server_configured() -> None:
    instances = EnvInstances()
    repo = parse_azure_devops_remote(SERVICES_REMOTE, instances)
    assert repo == AzureRepo("org", "project", "repo")
    assert repo is not None and repo.base_url is None
    remote = resolve_remote(SERVICES_REMOTE)
    assert (remote.host, remote.repository) == ("dev.azure.com", "org/project/repo")
    pr = resolve_pr_url("https://Org.visualstudio.com/Project/_git/Repo/pullrequest/42")
    assert pr is not None
    assert (pr.host, pr.repository, pr.url) == (
        "dev.azure.com",
        "org/project/repo",
        SERVICES_PR,
    )
    assert parse_azure_devops_pr_url(SERVICES_PR, instances) == parse_azure_devops_pr_url(
        SERVICES_PR
    )


def test_services_ports_stay_rejected() -> None:
    instances = EnvInstances()
    assert parse_azure_devops_remote("https://dev.azure.com:8443/o/p/_git/r", instances) is None
    assert parse_azure_devops_pr_url(SERVICES_PR.replace(".com", ".com:8443"), instances) is None


# --- Client ----------------------------------------------------------------------------


def _client(handler: object, *, api_version: str | None = None) -> AzureDevOpsClient:
    return AzureDevOpsClient(
        "Coll",
        AzureToken("pat-value", "pat"),
        base_url=SERVER.base_url,
        api_version=api_version,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
    )


def test_client_targets_the_collection_with_basic_auth_and_default_version() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"value": []})

    with _client(handler) as client:
        client.find_pull_requests("Proj", "Repo", "feat")
    (request,) = seen
    assert request.url.host == "devops.example.com"
    assert request.url.path == "/tfs/Coll/Proj/_apis/git/repositories/Repo/pullrequests"
    assert request.url.params["api-version"] == "7.1"
    assert request.headers["Authorization"].startswith("Basic ")


def test_client_honors_per_host_api_version_for_plain_and_preview_calls() -> None:
    versions: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        versions.append(request.url.params["api-version"])
        return httpx.Response(200, json={"value": [], "authenticatedUser": {}})

    with _client(handler, api_version="7.2") as client:
        client.find_pull_requests("Proj", "Repo", "feat")
        client.connection_data()
    assert versions == ["7.2", "7.2-preview.1"]


def test_panel_routes_requests_and_build_links_to_the_reference_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.runner.git_providers import azure_devops as provider
    from omnigent.runner.session_prs import PullRequestRef

    monkeypatch.setenv(HOSTS_ENV, "devops.example.com/tfs@7.0")
    reference = PullRequestRef.from_url(PR_URL)
    repo = provider._reference_repo(reference)
    assert repo is not None
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    panel = provider.AzureDevOpsPullRequests(transport=httpx.MockTransport(respond))
    with panel._client(repo, AzureToken("t", "pat")) as client:
        client.connection_data()
    assert (
        str(requests[0].url)
        == f"{SERVER.base_url}/coll/_apis/connectionData?api-version=7.0-preview.1"
    )
    build = {"configuration": {"type": {"displayName": "Build"}}}
    runs = provider._evaluation_runs([{**build, "context": {"buildId": 8}}, build], repo)
    assert [run["url"] for run in runs] == [
        f"{SERVER.base_url}/coll/proj/_build/results?buildId=8",
        None,
    ]
    monkeypatch.delenv(HOSTS_ENV)
    assert provider._reference_repo(reference) is None


@pytest.mark.parametrize("url", [PR_URL, SERVICES_PR], ids=["server", "services"])
@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (httpx.ConnectError, "Cannot reach the Azure DevOps server {host} from the host"),
        (httpx.ReadTimeout, "Cannot reach the Azure DevOps server {host} from the host"),
        (503, "Azure DevOps could not load the pull request. Try again shortly."),
    ],
    ids=["refused", "timeout", "503"],
)
def test_attaching_a_pr_that_fails_to_load_does_not_blame_the_credential(
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    failure: int | type[httpx.TransportError],
    said: str,
) -> None:
    """A stopped or failing server says nothing about the sign-in, which may well work."""
    from omnigent.runner.git_providers import azure_devops as provider
    from omnigent.runner.session_prs import PullRequestRef

    monkeypatch.setenv("AZURE_DEVOPS_EXT_PAT", "secret")
    reference = PullRequestRef.from_url(url)

    def respond(request: httpx.Request) -> httpx.Response:
        if isinstance(failure, int):
            return httpx.Response(failure, json={"message": "unavailable"})
        raise failure("request failed", request=request)

    panel = provider.AzureDevOpsPullRequests(transport=httpx.MockTransport(respond))
    with pytest.raises(ValueError) as excinfo:
        panel.verify_accessible("", reference)
    assert str(excinfo.value) == said.format(host=reference.host)


def test_client_refuses_entra_tokens_on_server() -> None:
    with pytest.raises(AzureDevOpsError):
        AzureDevOpsClient("Coll", AzureToken("t", "bearer"), base_url=SERVER.base_url)


def test_client_refuses_requests_leaving_the_server_port() -> None:
    client = AzureDevOpsClient(
        "Coll",
        AzureToken("p", "pat"),
        base_url="https://devops.example.com:8443",
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"value": []})),
    )
    with client:
        assert client.find_pull_requests("P", "R", "b") == []
        client._origin = httpx.URL("https://devops.example.com:9443")
        with pytest.raises(AzureDevOpsError):
            client.find_pull_requests("P", "R", "b")


def test_resolve_server_token_reads_only_the_pat(monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_server_token("devops.example.com") is None
    monkeypatch.setenv("AZURE_DEVOPS_EXT_PAT", " secret ")
    assert resolve_server_token("devops.example.com") == AzureToken("secret", "pat")


def test_the_services_pat_goes_only_to_a_server_this_host_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A host only the Omnigent server stamped never receives the user's Services PAT.
    monkeypatch.setenv("AZURE_DEVOPS_EXT_PAT", "cloud")
    assert resolve_server_token("stamped.example.com") is None
    assert resolve_server_token("devops.example.com:8443") is None
    assert resolve_server_token("devops.example.com") == AzureToken("cloud", "pat")


# --- Observer --------------------------------------------------------------------------


def _segment(command: str) -> ShellSegment:
    tokens = tuple(shlex.split(command))
    return ShellSegment(raw_tokens=tokens, invocation_tokens=tokens)


def test_observer_reads_server_pr_objects_from_web_and_api_urls() -> None:
    by_web = pr_from_object(
        {
            "pullRequestId": 7,
            "repository": {"webUrl": "https://devops.example.com/tfs/Coll/Proj/_git/Repo"},
        }
    )
    by_api = pr_from_object(
        {
            "pullRequestId": 7,
            "repository": {
                "name": "Repo",
                "project": {"name": "Proj"},
                "url": "https://devops.example.com/tfs/Coll/_apis/git/repositories/9a8b",
            },
        }
    )
    assert by_web is not None and by_api is not None
    assert by_web.url == by_api.url == CANONICAL
    assert by_web.host == "devops.example.com"


def test_observer_ignores_an_unconfigured_server_api_url() -> None:
    assert (
        pr_from_object(
            {
                "pullRequestId": 7,
                "repository": {
                    "name": "R",
                    "project": {"name": "P"},
                    "url": "https://other.example.com/tfs/Coll/_apis/git/repositories/1",
                },
            }
        )
        is None
    )


def test_observer_targets_a_server_pr_named_by_az_options() -> None:
    (operation,) = shell_pr_operations(
        [
            _segment(
                "az repos pr update --id 7 --org https://devops.example.com/tfs/Coll"
                " --project Proj --repository Repo"
            )
        ]
    )
    assert operation.target is not None and operation.target.url == CANONICAL
