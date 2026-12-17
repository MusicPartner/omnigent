"""Azure DevOps access through MCP tools, git and az repos, through the public policy."""

from __future__ import annotations

from collections.abc import Iterator
from importlib import metadata

import pytest

from omnigent.git_providers import reset_for_tests
from omnigent.policies.builtins.azure_devops import azure_devops_policy
from omnigent.policies.function import resolve_function_policy
from omnigent.policies.registry import get_registry, load_registry, validate_factory_params
from omnigent.policies.types import EvaluationContext
from omnigent.spec.types import FunctionPolicySpec, FunctionRef, Phase, PolicyAction
from tests.policies.builtins.helpers import tool_call_event

_HANDLER = "omnigent.policies.builtins.azure_devops.azure_devops_policy"
_SERVICES = "https://dev.azure.com/org/web/_git/app"
_SERVER = "https://devops.example.com/Coll/Proj/_git/Repo"
_REPO_GUID = "7d3e9a40-2222-4b5c-8d6e-000000000002"
_WRITABLE = {"write_repos": [_SERVICES, "Proj/Repo"]}


@pytest.fixture(autouse=True)
def server_host(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Configure one Server host and turn the ``azure_devops_server`` feature on."""
    monkeypatch.setattr(metadata, "entry_points", lambda **_: ())
    monkeypatch.setenv("OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS", "devops.example.com")
    monkeypatch.setenv("OMNIGENT_FEATURES", "azure_devops_server")
    reset_for_tests()
    yield
    reset_for_tests()


def _result(tool: str, arguments: dict[str, object], **configuration: object) -> str:
    policy = azure_devops_policy(**configuration)
    response = policy(tool_call_event(tool, arguments))
    return response["result"] if response else "ALLOW"


def _shell(command: str, **configuration: object) -> str:
    return _result("Bash", {"command": command}, **configuration)


# MCP tools: names from a typical server; the arguments decide first.


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_pull_request", {"repositoryId": "Repo", "pullRequestId": 7}),
        ("list_pull_requests", {"repositoryId": "Repo", "options": {"status": "active"}}),
        ("list_pull_request_thread_comments", {"repositoryId": "Repo", "pullRequestId": 7}),
        ("get_work_item", {"workItemId": 5}),
        ("query_work_items", {"wiql": "SELECT [System.Id] FROM WorkItems"}),
        ("search_code", {"options": {"searchText": "main", "repository": "Repo"}}),
        ("documents_list", {"workItemId": 5}),
        ("repo_get_pull_request_by_id", {"repositoryId": "Repo", "pullRequestId": 7}),
    ],
)
def test_mcp_reads_are_allowed(tool: str, arguments: dict[str, object]) -> None:
    assert _result(f"mcp__azure-devops__{tool}", arguments) == "ALLOW"


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("create_pull_request", {"repositoryId": "Repo", "project": "Proj", "title": "T"}),
        ("update_pull_request", {"repositoryId": "Repo", "project": "Proj", "pullRequestId": 7}),
        ("anything", {"repositoryId": "Repo", "project": "Proj", "vote": 10}),
        ("pull_request_thread", {"repositoryId": "Repo", "project": "Proj", "content": "Hi"}),
        ("complete_pull_request", {"repositoryId": "Repo", "project": "Proj"}),
    ],
)
def test_mcp_writes_on_an_allowed_repository_ask_by_default(
    tool: str, arguments: dict[str, object]
) -> None:
    assert _result(f"mcp__ado__{tool}", arguments, **_WRITABLE) == "ASK"
    assert (
        _result(f"mcp__ado__{tool}", arguments, ask_before_mcp_writes=False, **_WRITABLE)
        == "ALLOW"
    )


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"repositoryId": "Other", "project": "Proj", "title": "T"}, "DENY"),
        ({"repositoryId": "Repo", "project": "Proj", "targetRefName": "refs/heads/x"}, "DENY"),
        ({"repositoryId": "Repo", "title": "T"}, "ASK"),
        ({"repositoryId": _REPO_GUID, "project": "Proj", "title": "T"}, "ASK"),
        ({"workItemId": 5, "updates": [{"op": "add"}]}, "ASK"),
    ],
    ids=["other-repo", "other-branch", "default-project", "repository-id", "no-repository"],
)
def test_mcp_writes_outside_the_allowlist(arguments: dict[str, object], expected: str) -> None:
    configuration = {**_WRITABLE, "write_branches": ["main"], "ask_before_mcp_writes": False}
    assert _result("ado__create_pull_request", arguments, **configuration) == expected


def test_mcp_deletes_are_denied_unless_allowed() -> None:
    arguments = {"repositoryId": "Repo", "project": "Proj", "branchName": "old"}
    assert _result("ado__delete_branch", arguments, **_WRITABLE) == "DENY"
    completion = {"repositoryId": "Repo", "project": "Proj", "deleteSourceBranch": True}
    assert _result("ado__update_pull_request", completion, **_WRITABLE) == "DENY"
    assert _result("ado__delete_branch", arguments, allow_destructive=True, **_WRITABLE) == "ASK"


def test_mcp_restricted_reads() -> None:
    configuration = {"read_all": False, "read_repos": ["Proj/Repo"]}
    named = {"repositoryId": "Repo", "project": "Proj"}
    assert _result("ado__list_branches", named, **configuration) == "ALLOW"
    other = {"repositoryId": "Other", "project": "Proj"}
    assert _result("ado__list_branches", other, **configuration) == "DENY"
    assert _result("ado__list_branches", {"repositoryId": "Repo"}, **configuration) == "ASK"


def test_unclassifiable_tools_ask_and_other_servers_are_ignored() -> None:
    assert _result("ado__frobnicate", {"repositoryId": "Repo"}) == "ASK"
    assert _result("mcp__github__create_pull_request", {"owner": "o", "repo": "r"}) == "ALLOW"
    assert _result("tracker__create_issue", {"repositoryId": "Repo", "title": "T"}) == "ALLOW"
    assert _result("tracker__create_issue", {"title": "T"}, mcp_servers=["tracker"]) == "ASK"


# Proxy tools: a gateway runs another tool by name, and the policy judges that inner tool.

_PROXY = "mcp__gateway__run_tool"
_GATEWAY = {"mcp_servers": ["gateway"]}
_PROJECT = {"project": "Proj"}
_VOTE = {"repositoryId": "Repo", "project": "Proj", "pullRequestId": 7, "vote": 10}


def _proxy_result(call: dict[str, object], **configuration: object) -> str:
    return _result(_PROXY, call, **_GATEWAY, **configuration)


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("list_repositories", _PROJECT),
        ("get_pull_request", {"repositoryId": "Repo", "project": "Proj", "pullRequestId": 7}),
    ],
)
def test_proxied_reads_are_allowed(tool: str, arguments: dict[str, object]) -> None:
    call = {"tool": tool, "arguments": arguments}
    assert _proxy_result(call) == "ALLOW"
    assert _result("mcp__gateway__Run_Tool", call, **_GATEWAY) == "ALLOW"


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    [
        ("update_pull_request", _VOTE, "ASK"),
        ("create_pull_request", {"repositoryId": "Repo", "project": "Proj", "title": "T"}, "ASK"),
        (
            "create_pull_request",
            {"repositoryId": "Other", "project": "Proj", "title": "T"},
            "DENY",
        ),
        ("create_pull_request", {"repositoryId": "Repo", "title": "T"}, "ASK"),
    ],
    ids=["vote", "allowed-repo", "other-repo", "default-project"],
)
def test_proxied_writes_match_the_direct_call(
    tool: str, arguments: dict[str, object], expected: str
) -> None:
    call = {"tool": tool, "arguments": arguments}
    assert _result(f"mcp__ado__{tool}", arguments, **_WRITABLE) == expected
    assert _proxy_result(call, **_WRITABLE) == expected
    allowed = {**_WRITABLE, "ask_before_mcp_writes": False}
    assert _proxy_result(call, **allowed) == _result(f"mcp__ado__{tool}", arguments, **allowed)


@pytest.mark.parametrize(
    ("name_key", "arguments_key"),
    [("tool", "arguments"), ("tool_name", "args"), ("name", "input"), ("tool_name", "tool_args")],
)
def test_proxy_key_names_vary(name_key: str, arguments_key: str) -> None:
    other = {"repositoryId": "Other", "project": "Proj", "title": "T"}
    call = {name_key: "create_pull_request", arguments_key: other}
    assert _proxy_result(call, **_WRITABLE) == "DENY"


def test_proxied_repository_is_extracted_from_nested_arguments() -> None:
    restricted = {"read_all": False, "read_repos": ["Proj/Repo"]}
    nested = {"options": {"project": "Proj", "repository": "Repo"}}
    assert _proxy_result({"tool": "list_branches", "arguments": nested}, **restricted) == "ALLOW"
    other = {"options": {"project": "Proj", "repository": "Other"}}
    assert _proxy_result({"tool": "list_branches", "arguments": other}, **restricted) == "DENY"
    unnamed = {"options": {"repository": "Repo"}}
    assert _proxy_result({"tool": "list_branches", "arguments": unnamed}, **restricted) == "ASK"
    # The inner arguments alone name the repository; the proxy's own top-level keys are ignored.
    inner = {"project": "Proj", "repositoryId": "Repo"}
    call = {"tool": "list_branches", "arguments": inner, "repositoryId": "Other"}
    assert _proxy_result(call, **restricted) == "ALLOW"
    nested_write = {"options": {"project": "Proj", "repositoryId": "Other"}}
    assert _proxy_result(
        {"tool": "create_pull_request", "arguments": nested_write}, **_WRITABLE
    ) == ("DENY")


@pytest.mark.parametrize(
    "call",
    [
        {"arguments": {"repositoryId": "Repo", "project": "Proj"}},
        {"tool": 5, "arguments": _PROJECT},
        {"tool": "  ", "arguments": _PROJECT},
        {},
    ],
    ids=["missing-name", "non-string-name", "blank-name", "no-arguments"],
)
def test_proxy_call_without_an_inner_name_asks(call: dict[str, object]) -> None:
    assert _proxy_result(call, **_WRITABLE) == "ASK"


def test_custom_proxy_tools_replace_the_defaults() -> None:
    custom = {"proxy_tools": ["dispatch"]}
    call = {"tool": "list_repositories", "arguments": _PROJECT}
    assert _result("mcp__gateway__dispatch", call, **_GATEWAY, **custom) == "ALLOW"
    # Once run_tool is not a proxy, its name is a write verb and the call asks.
    assert _proxy_result(call, **custom) == "ASK"
    nameless = {"arguments": _PROJECT}
    assert _result("mcp__gateway__dispatch", nameless, **_GATEWAY, **custom) == "ASK"


@pytest.mark.parametrize(
    ("tool", "expected"),
    [("run_pipeline", "ASK"), ("run_tool_status", "ASK"), ("search_tools", "ALLOW")],
)
def test_non_proxy_tools_are_judged_by_their_own_name(tool: str, expected: str) -> None:
    call = {"tool": "list_repositories", "arguments": _PROJECT}
    assert _result(f"mcp__gateway__{tool}", call, **_GATEWAY) == expected


# git


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (f"git push {_SERVICES} feature", "ALLOW"),
        (f"git push {_SERVER}.git HEAD:refs/heads/feature", "ALLOW"),
        ("git push https://devops.example.com/Coll/Proj/_git/Other feature", "DENY"),
        (f"git push --force {_SERVICES} feature", "DENY"),
        (f"git push {_SERVICES} +feature", "DENY"),
        (f"git push {_SERVICES} :feature", "DENY"),
        (f"git push {_SERVICES} refs/tags/v1", "DENY"),
        ("git push origin feature", "ASK"),
        ("git push https://example.com/team/app.git feature", "ALLOW"),
        ("git status && git commit -m done", "ALLOW"),
        (f"git clone {_SERVER}", "ALLOW"),
    ],
)
def test_git_remote_commands(command: str, expected: str) -> None:
    assert _shell(command, **_WRITABLE) == expected


def test_git_branch_allowlist() -> None:
    configuration = {**_WRITABLE, "write_branches": ["feature"]}
    assert _shell(f"git push {_SERVICES} feature", **configuration) == "ALLOW"
    assert _shell(f"git push {_SERVICES} main", **configuration) == "DENY"
    assert _shell(f"git push {_SERVICES}", **configuration) == "ASK"


def test_git_restricted_reads() -> None:
    configuration = {"read_all": False, "read_repos": [_SERVER]}
    assert _shell(f"git fetch {_SERVER}", **configuration) == "ALLOW"
    assert _shell(f"git fetch {_SERVICES}", **configuration) == "DENY"
    assert _shell("git fetch origin", **configuration) == "ASK"


_OTHER = "https://dev.azure.com/org/web/_git/other"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (f"git push --repo={_OTHER} main", "DENY"),
        (f"git push --repo {_OTHER}", "DENY"),
        (f"git push --repo={_OTHER}", "DENY"),
        (f"git push --force --repo={_SERVICES} main", "DENY"),
        (f"git push --repo={_SERVICES} --delete main", "DENY"),
        (f"git push --repo {_SERVICES} --force", "DENY"),
        (f"git push --repo={_SERVICES} --tags", "DENY"),
        (f"git push --repo={_SERVICES} refs/tags/v1", "DENY"),
        # An option that obscures the remote asks even when the URL is allowed.
        (f"git push --repo={_SERVICES} feature", "ASK"),
        ("git push --force -o ci.link=https://example.com origin main", "ASK"),
        ("git push --push-option=ci.link=https://example.com origin main", "ASK"),
        ("git push --push-option ci.link=https://example.com origin main", "ASK"),
        (f"git push -o ci.link=https://example.com {_SERVICES} feature", "ALLOW"),
        (f"git push --force -o ci.link=https://example.com {_SERVICES} feature", "DENY"),
        (f"git push -o ci.link={_SERVICES} {_OTHER} feature", "DENY"),
        ("git push -o ci.link=https://example.com https://example.com/team/app.git x", "ALLOW"),
    ],
)
def test_git_push_remote_comes_from_the_push_arguments(command: str, expected: str) -> None:
    assert _shell(command, **_WRITABLE) == expected


@pytest.mark.parametrize(
    "command",
    [
        "git push --force origin feature",
        "git push origin :feature",
        "git push --delete origin feature",
        "git push --tags origin",
        "git push origin refs/tags/v1",
        "git push",
    ],
)
def test_git_push_to_an_alias_asks_before_the_deny_rules(command: str) -> None:
    assert _shell(command, **_WRITABLE) == "ASK"


def test_git_push_to_another_host_stays_outside_the_policy() -> None:
    command = "git push --force https://example.com/team/app.git feature"
    assert _shell(command, **_WRITABLE) == "ALLOW"


def test_git_read_remote_ignores_option_values() -> None:
    configuration = {"read_all": False, "read_repos": [_SERVER]}
    assert _shell("git fetch -o ci.link=https://example.com origin", **configuration) == "ASK"
    assert (
        _shell("git fetch --upload-pack x https://example.com/a.git", **configuration) == "ALLOW"
    )
    assert _shell(f"git clone --depth 1 {_SERVER}", **configuration) == "ALLOW"
    assert _shell(f"git clone --reference {_SERVER} {_SERVICES}", **configuration) == "DENY"


# az repos


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("az repos pr list --org https://dev.azure.com/org -p web -r app", "ALLOW"),
        ("az repos list", "ALLOW"),
        (
            "az repos pr create --org https://dev.azure.com/org -p web -r app "
            "--source-branch feature --target-branch main --title T",
            "ALLOW",
        ),
        ("az repos pr create -p Proj -r Repo --target-branch main --title T", "ALLOW"),
        ("az repos pr create --org https://dev.azure.com/org -p web -r other", "DENY"),
        ("az repos pr update --id 7 --status completed", "ASK"),
        ("az repos pr set-vote --id 7 --vote approve", "ASK"),
        ("az repos delete --id 1 --yes", "DENY"),
        ("az repos ref delete --name heads/old -p Proj -r Repo", "DENY"),
        ("az repos pr update -p Proj -r Repo --id 7 --delete-source-branch true", "DENY"),
        ("az --output json repos pr list", "ALLOW"),
        ("az group list", "ALLOW"),
        ("az repos pr create --help", "ALLOW"),
    ],
)
def test_az_repos_commands(command: str, expected: str) -> None:
    assert _shell(command, **_WRITABLE) == expected


def test_az_repos_branch_allowlist() -> None:
    configuration = {**_WRITABLE, "write_branches": ["main"]}
    command = "az repos pr create -p Proj -r Repo --target-branch {} --title T"
    assert _shell(command.format("main"), **configuration) == "ALLOW"
    assert _shell(command.format("release"), **configuration) == "DENY"
    assert _shell("az repos ref create -p Proj -r Repo --name heads/x", **configuration) == "DENY"


# The real `az repos pr update` takes only --id; its -p/-r cases here exercise the policy with
# a known repository (test_az_pr_update_by_id_only covers the real form).
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("az repos pr create -p Proj -r Repo -s feature --auto-complete true", "ASK"),
        ("az repos pr create -p Proj -r Repo -s feature --title T", "ASK"),
        ("az repos pr create -p Proj -r Repo -s feature -t dev --auto-complete", "ALLOW"),
        ("az repos pr create -p Proj -r Repo -s feature -t main --auto-complete", "DENY"),
        ("az repos pr update -p Proj -r Repo --id 7 --status completed", "ASK"),
        ("az repos pr update -p Proj -r Repo --id 7 --auto-complete", "ASK"),
        ("az repos pr update -p Proj -r Repo --id 7 --auto-complete false", "ALLOW"),
        ("az repos pr update -p Proj -r Repo --id 7 --title T", "ALLOW"),
    ],
)
def test_az_pull_requests_landing_on_an_unnamed_branch_ask(command: str, expected: str) -> None:
    assert _shell(command, **_WRITABLE, write_branches=["dev"]) == expected


@pytest.mark.parametrize(
    ("tool", "extra", "expected"),
    [
        ("repo_update_pull_request", {"pullRequestId": 7, "status": "Completed"}, "ASK"),
        ("update_pull_request", {"pullRequestId": 7, "autoCompleteSetBy": {"id": "u"}}, "ASK"),
        ("update_pull_request", {"pullRequestId": 7, "autoComplete": True}, "ASK"),
        ("complete_pull_request", {"pullRequestId": 7}, "ASK"),
        ("repo_create_pull_request", {"sourceRefName": "refs/heads/x", "title": "T"}, "ASK"),
        ("createPullRequest", {"sourceRefName": "refs/heads/x", "title": "T"}, "ASK"),
        ("repo_create_pull_request", {"targetRefName": "refs/heads/dev", "title": "T"}, "ALLOW"),
        ("repo_create_pull_request", {"targetRefName": "refs/heads/main", "title": "T"}, "DENY"),
        ("update_pull_request", {"pullRequestId": 7, "title": "T"}, "ALLOW"),
        ("create_pull_request_thread", {"pullRequestId": 7, "content": "Hi"}, "ALLOW"),
    ],
)
def test_mcp_pull_requests_landing_on_an_unnamed_branch_ask(
    tool: str, extra: dict[str, object], expected: str
) -> None:
    arguments = {"project": "Proj", "repositoryId": "Repo", **extra}
    configuration = {**_WRITABLE, "write_branches": ["dev"], "ask_before_mcp_writes": False}
    assert _result(f"mcp__ado__{tool}", arguments, **configuration) == expected


def test_windows_shell_forms_are_inspected() -> None:
    command = f"& git.exe push --force {_SERVICES} feature"
    assert _result("PowerShell", {"command": command}, **_WRITABLE) == "DENY"


def test_flag_off_abstains(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OMNIGENT_FEATURES")
    reset_for_tests()
    assert _shell(f"git push --force {_SERVICES} feature") == "ALLOW"
    assert _result("ado__create_pull_request", {"repositoryId": "Repo", "title": "T"}) == "ALLOW"


def test_registered_with_valid_parameters() -> None:
    load_registry()
    assert any(entry.handler == _HANDLER for entry in get_registry())
    configuration = {
        "read_all": False,
        "read_repos": [_SERVER],
        "write_repos": ["Proj/Repo"],
        "write_branches": ["main"],
        "ask_before_mcp_writes": True,
        "mcp_servers": ["azure-devops"],
        "proxy_tools": ["run_tool"],
    }
    assert validate_factory_params(_HANDLER, configuration) is None


@pytest.mark.asyncio
async def test_policy_resolution_preserves_allow_deny_and_ask() -> None:
    policy = resolve_function_policy(
        FunctionPolicySpec(
            name="azure_devops",
            on=None,
            function=FunctionRef(path=_HANDLER, arguments={"write_repos": ["Proj/Repo"]}),
        )
    )
    for command, expected in [
        (f"git push {_SERVER} feature", PolicyAction.ALLOW),
        ("git push https://devops.example.com/Coll/Proj/_git/Other feature", PolicyAction.DENY),
        ("git push origin feature", PolicyAction.ASK),
    ]:
        result = await policy.evaluate(
            EvaluationContext(
                phase=Phase.TOOL_CALL,
                tool_name="sys_os_shell",
                content={"name": "sys_os_shell", "arguments": {"command": command}},
            ),
            {},
        )
        assert result.action == expected


def test_invalid_entries_are_rejected() -> None:
    with pytest.raises(ValueError, match="repository entries"):
        azure_devops_policy(write_repos=[" "])
    with pytest.raises(ValueError, match="proxy tool names"):
        azure_devops_policy(proxy_tools=[" "])


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (f"git push {_SERVICES} tag v1", "DENY"),
        (f"git push {_SERVICES} feature tag v1", "DENY"),
        ("git push origin tag v1", "ASK"),
        # A matching refspec pushes every matching branch; it deletes nothing.
        (f"git push {_SERVICES} :", "ALLOW"),
        (f"git push {_SERVICES} +:", "DENY"),
        (f"git push {_SERVICES} :feature", "DENY"),
    ],
)
def test_git_push_refspec_forms(command: str, expected: str) -> None:
    assert _shell(command, **_WRITABLE) == expected


def test_git_push_matching_refspec_has_no_known_branch() -> None:
    assert _shell(f"git push {_SERVICES} :", **_WRITABLE, write_branches=["feature"]) == "ASK"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (
            f"git -c url.{_OTHER}.insteadOf=https://example.com/x push https://example.com/x f",
            "ASK",
        ),
        (f"git -c url.{_OTHER}.pushInsteadOf={_SERVICES} push {_SERVICES} feature", "ASK"),
        (f"git -curl.{_OTHER}.insteadof=https://example.com/ push https://example.com/x f", "ASK"),
        (f"git --config-env=url.{_OTHER}.insteadOf=REWRITE push https://example.com/x f", "ASK"),
        (f"git -c url.{_OTHER}.insteadOf=x push --force {_SERVICES} feature", "DENY"),
        ("git -c user.name=agent push https://example.com/x feature", "ALLOW"),
        (f"git config url.{_OTHER}.insteadOf https://example.com/x", "ASK"),
        (f"git config --global url.{_OTHER}.pushInsteadOf https://example.com/", "ASK"),
        (f"git config set url.{_OTHER}.insteadOf https://example.com/", "ASK"),
        (f"git config --get url.{_OTHER}.insteadOf", "ALLOW"),
        ("git config get --all url.https://example.com/.insteadOf", "ALLOW"),
        ("git config user.name agent", "ALLOW"),
    ],
)
def test_git_url_rewrites_hide_the_real_remote(command: str, expected: str) -> None:
    assert _shell(command, **_WRITABLE) == expected


def test_git_reads_through_a_url_rewrite_ask_when_reads_are_restricted() -> None:
    restricted = {"read_all": False, "read_repos": [_SERVICES]}
    for command in (
        f"git -c url.{_OTHER}.insteadOf=https://example.com/x fetch https://example.com/x",
        f"git clone -c url.{_OTHER}.insteadOf=https://example.com/x https://example.com/x",
        f"git clone --config=url.{_OTHER}.insteadOf={_SERVICES} {_SERVICES}",
    ):
        assert _shell(command, **restricted) == "ASK"
        assert _shell(command) == "ALLOW"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (f"git ls-remote --server-option={_OTHER} {_SERVICES}", "ALLOW"),
        (f"git ls-remote --server-option {_OTHER} {_SERVICES}", "ALLOW"),
        (f"git fetch -o {_OTHER} {_SERVICES}", "ALLOW"),
        (f"git pull -o{_OTHER} {_SERVICES}", "ALLOW"),
        (f"git ls-remote --server-option={_SERVICES} {_OTHER}", "DENY"),
        (f"git ls-remote --server-option={_SERVICES} origin", "ASK"),
        (f"git clone --reference {_OTHER} {_SERVICES}", "DENY"),
    ],
)
def test_git_read_server_options_do_not_name_the_repository(command: str, expected: str) -> None:
    assert _shell(command, read_all=False, read_repos=[_SERVICES]) == expected


_WEB_APP_PR = "az repos pr create -p web -r app --target-branch {} --title T"


def test_url_scoped_entries_need_a_known_organization() -> None:
    url_scoped = {"write_repos": [_SERVICES], "write_branches": ["main"]}
    # Without --org the CLI's default organization is used, which the policy cannot see.
    assert _shell(_WEB_APP_PR.format("main"), **url_scoped) == "ASK"
    assert _shell(_WEB_APP_PR.format("release"), **url_scoped) == "DENY"
    with_org = _WEB_APP_PR.format("main") + " --org https://dev.azure.com/org"
    assert _shell(with_org, **url_scoped) == "ALLOW"
    assert _shell(_WEB_APP_PR.format("main"), write_repos=["web/app"]) == "ALLOW"
    restricted = {"read_all": False, "read_repos": [_SERVICES]}
    assert _shell("az repos pr list -p web -r app", **restricted) == "ASK"
    assert _shell(
        "az repos pr list -p web -r app --org https://dev.azure.com/org", **restricted
    ) == ("ALLOW")
    arguments = {"repositoryId": "app", "project": "web", "title": "T"}
    mcp = {"write_repos": [_SERVICES], "ask_before_mcp_writes": False}
    assert _result("ado__create_pull_request", arguments, **mcp) == "ASK"
    deletes = {**arguments, "deleteSourceBranch": True}
    assert _result("ado__update_pull_request", deletes, **mcp) == "DENY"


@pytest.mark.parametrize(
    "arguments",
    [
        {"completionOptions": {"deleteSourceBranch": True}},
        {"body": {"status": "completed", "completionOptions": {"deleteSourceBranch": "true"}}},
        {"pullRequest": {"completionOptions": {"deleteSourceBranch": True}}},
    ],
    ids=["top-level", "body", "pull-request"],
)
def test_mcp_completion_options_delete_source_branch(arguments: dict[str, object]) -> None:
    call = {"repositoryId": "Repo", "project": "Proj", "pullRequestId": 7, **arguments}
    assert _result("ado__update_pull_request", call, **_WRITABLE) == "DENY"
    assert _result("ado__update_pull_request", call, allow_destructive=True, **_WRITABLE) == "ASK"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("az repos pr update --id 7 --title T", "ASK"),
        ("az repos pr update --id 7 --org https://dev.azure.com/org --status completed", "ASK"),
        ("az repos pr update --id 7 --delete-source-branch true", "DENY"),
        ("az repos pr update --id 7 --delete-source-branch", "DENY"),
        ("az repos pr update --id 7 --delete-source-branch --title T", "DENY"),
        ("az repos pr update --id 7 --delete-source-branch false", "ASK"),
    ],
)
def test_az_pr_update_by_id_only(command: str, expected: str) -> None:
    assert _shell(command, **_WRITABLE) == expected
