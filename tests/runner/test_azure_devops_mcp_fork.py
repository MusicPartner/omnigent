"""Azure DevOps pull requests that agents create or change through any Azure DevOps MCP server.

The observer, the provider registry and both providers' hooks are real. Results follow the
shapes an Azure DevOps Server MCP server returns: arrays of pull request objects whose
repository carries a REST ``url`` and ``projectReference`` but no web URL.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from importlib import metadata
from typing import Any

import pytest

from omnigent.git_providers import reset_for_tests
from omnigent.runner.git_providers import azure_devops_mcp
from omnigent.runner.git_providers.azure_devops_observer import pr_from_object
from omnigent.runner.pr_observer import extract_prs
from omnigent.runner.session_prs import PullRequestRef

HOSTS_ENV = "OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS"
SERVER = "https://devops.example.com"
PROJECT_ID = "0b6f2c1e-1111-4a2b-9c3d-000000000001"
REPO_ID = "7d3e9a40-2222-4b5c-8d6e-000000000002"
REST_REPO = f"{SERVER}/Coll/{PROJECT_ID}/_apis/git/repositories/{REPO_ID}"
SERVER_PR = f"{SERVER}/coll/proj/_git/repo/pullrequest/7"
SERVICES_PR = "https://dev.azure.com/org/web/_git/app/pullrequest/12"


def server_pr(number: int = 7, **fields: Any) -> dict[str, Any]:
    """Return a pull request object as an Azure DevOps Server MCP server lists it."""
    return {
        "pullRequestId": number,
        "codeReviewId": number,
        "status": "Active",
        "title": "Add the pipeline",
        "sourceRefName": "refs/heads/feature",
        "targetRefName": "refs/heads/main",
        "isDraft": False,
        "createdBy": {"displayName": "Example User", "id": "1"},
        "reviewers": [{"vote": 0, "isRequired": True, "displayName": "Reviewer"}],
        "url": f"{REST_REPO}/pullRequests/{number}",
        "repository": {
            "id": REPO_ID,
            "name": "Repo",
            "url": REST_REPO,
            "projectReference": {"id": PROJECT_ID, "name": "Proj"},
            "isFork": False,
        },
        **fields,
    }


def services_pr() -> dict[str, Any]:
    """Return a pull request object whose repository carries a Services web URL."""
    return {
        "pullRequestId": 12,
        "repository": {
            "id": "9a8b",
            "name": "app",
            "webUrl": "https://dev.azure.com/org/web/_git/app",
            "project": {"id": "5e1f", "name": "web"},
        },
    }


def ref(url: str) -> PullRequestRef:
    return PullRequestRef.from_url(url)


def envelope(value: object) -> dict[str, Any]:
    """Wrap a value as MCP text content, as harnesses report MCP results."""
    return {"content": [{"type": "text", "text": json.dumps(value)}]}


@pytest.fixture(autouse=True)
def server_host(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Configure one Server host and turn the ``azure_devops_server`` feature on."""
    monkeypatch.setattr(metadata, "entry_points", lambda **_: ())
    monkeypatch.setenv(HOSTS_ENV, "devops.example.com")
    monkeypatch.setenv("OMNIGENT_FEATURES", "azure_devops_server")
    reset_for_tests()
    yield
    reset_for_tests()


CREATE = {
    "repositoryId": "Repo",
    "title": "Add the pipeline",
    "sourceRefName": "refs/heads/feature",
    "targetRefName": "refs/heads/main",
}


@pytest.mark.parametrize(
    "result",
    [server_pr(), [server_pr()], {"value": [server_pr()]}, envelope(server_pr())],
    ids=["object", "array", "value", "text-content"],
)
def test_a_created_server_pr_attaches(result: object) -> None:
    assert extract_prs("mcp__azure-devops__create_pull_request", CREATE, result) == (
        [ref(SERVER_PR)],
        True,
    )


def test_a_server_pr_resolves_from_its_rest_url_and_project_reference() -> None:
    assert azure_devops_mcp.pr_reference(server_pr()) == ref(SERVER_PR)


def test_the_pr_url_names_the_collection_when_the_repository_has_no_url() -> None:
    obj = server_pr()
    del obj["repository"]["url"]
    assert azure_devops_mcp.pr_reference(obj) == ref(SERVER_PR)


def test_a_server_prefix_before_the_collection_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(HOSTS_ENV, "devops.example.com/tfs")
    reset_for_tests()
    obj = server_pr()
    obj["repository"]["url"] = f"{SERVER}/tfs/Coll/{PROJECT_ID}/_apis/git/repositories/{REPO_ID}"
    obj["repository"]["project"] = {"name": "Proj"}
    assert pr_from_object(obj) == ref(f"{SERVER}/tfs/coll/proj/_git/repo/pullrequest/7")


@pytest.mark.parametrize(
    ("arguments", "result"),
    [
        ({"repositoryId": "Repo", "pullRequestId": 7, "status": "completed"}, server_pr()),
        ({"repositoryId": REPO_ID, "pullRequestId": 7, "isDraft": False}, server_pr()),
        ({"repositoryId": "Repo", "pullRequestId": 7, "vote": 10}, server_pr()),
        (
            {"repositoryId": "Repo", "pullRequestId": "7", "pullRequest": {"title": "New"}},
            [server_pr(8), server_pr()],
        ),
    ],
    ids=["status", "draft", "vote", "nested-body"],
)
def test_a_changed_pr_attaches_as_worked_on(arguments: dict[str, object], result: object) -> None:
    assert extract_prs("ado__update_pull_request", arguments, result) == ([ref(SERVER_PR)], False)


def test_a_services_pr_change_attaches() -> None:
    arguments = {"repositoryId": "app", "project": "web", "pullRequestId": 12, "title": "T"}
    assert extract_prs("x__edit", arguments, services_pr()) == ([ref(SERVICES_PR)], False)


@pytest.mark.parametrize(
    ("arguments", "result"),
    [
        ({"repositoryId": "Other", "pullRequestId": 7, "status": "abandoned"}, server_pr()),
        ({"repositoryId": "Repo", "project": "Else", "pullRequestId": 7, "vote": 5}, server_pr()),
        ({"repositoryId": "Repo", "pullRequestId": 9, "status": "abandoned"}, server_pr()),
        ({"repositoryId": "Repo", "pullRequestId": 7, "vote": 10}, {"vote": 10, "id": "1"}),
        (CREATE, [server_pr(), server_pr(8)]),
    ],
    ids=["other-repo", "other-project", "other-id", "no-pr-object", "ambiguous-create"],
)
def test_a_result_that_does_not_name_the_pr_attaches_nothing(
    arguments: dict[str, object], result: object
) -> None:
    references, _ = extract_prs("ado__update_pull_request", arguments, result)
    assert references == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"repositoryId": "Repo", "pullRequestId": 7, "content": "Looks good"},
        {"repositoryId": "Repo", "pullRequestId": 7, "threadId": 3, "comments": []},
    ],
)
def test_a_comment_is_recognized_and_attaches_nothing(arguments: dict[str, object]) -> None:
    assert azure_devops_mcp.mcp_prs("t", arguments, server_pr()) == ([], False)


@pytest.mark.parametrize(
    "arguments",
    [
        {"repositoryId": "Repo", "pullRequestId": 7},
        {"repositoryId": "Repo", "pullRequestId": 7, "threadId": 3},
        {"repositoryId": "Repo", "options": {"status": "active", "targetBranch": "main"}},
        {"pullRequestSearchOptions": {"status": "active"}},
        {"repositoryId": "Repo", "sourceRefName": "refs/heads/a", "targetRefName": "main"},
    ],
    ids=["get", "thread-comments", "list", "list-by-project", "filter-without-title"],
)
def test_reads_are_not_recognized(arguments: dict[str, object]) -> None:
    assert azure_devops_mcp.mcp_prs("t", arguments, [server_pr()]) is None
    assert extract_prs("mcp__azure-devops__list_pull_requests", arguments, [server_pr()]) == (
        [],
        False,
    )


def test_an_azure_call_with_a_github_tool_name_is_left_to_azure_devops() -> None:
    # GitHub claims ``create_pull_request`` by name; the arguments are Azure DevOps.
    assert extract_prs("create_pull_request", CREATE, server_pr()) == ([ref(SERVER_PR)], True)


def test_a_github_call_stays_with_github() -> None:
    arguments = {"owner": "acme", "repo": "tools", "title": "T", "head": "f", "base": "main"}
    result = {"html_url": "https://github.com/acme/tools/pull/12", "number": 12}
    assert extract_prs("create_pull_request", arguments, result) == (
        [ref("https://github.com/acme/tools/pull/12")],
        True,
    )


def test_flag_off_keeps_todays_behaviour(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OMNIGENT_FEATURES")
    reset_for_tests()
    change = {"repositoryId": "Repo", "pullRequestId": 7, "status": "completed"}
    assert extract_prs("ado__update_pull_request", change, server_pr()) == ([], False)
    # GitHub keeps claiming its tool names, as before.
    assert extract_prs("create_pull_request", CREATE, server_pr()) == ([], True)
