"""Azure DevOps pull requests in MCP tool calls, while a Server host is configured.

Servers name their tools differently, so a call is judged by the shape of its arguments
and result, never by the tool's name:

- create: no pull request id, and a repository, a title, and source and target branches;
- change: a pull request id with a field that changes the pull request (status, title,
  description, draft, vote, reviewers, completion options, and so on);
- comment: a pull request id with comment text. Like a comment-only GitHub review it is
  recognized but attaches nothing;
- anything else, reads included, is not recognized.

The PR comes from the pull request objects in the result (``pullRequestId`` and
``repository``): the repository's ``webUrl``/``remoteUrl`` when present, else its ``name``,
its project (``project`` or ``projectReference``) and the organization or Server collection
of its REST ``url``. Results are objects, arrays, or ``{"value": [...]}``.
Registered in ``omnigent/_fork/azure_devops_mcp.py``.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping

from omnigent.git_providers.azure_devops_server import server_support_enabled
from omnigent.runner.git_providers.tool_output import result_objects
from omnigent.runner.session_prs import PullRequestRef

_McpPrs = Callable[[str, dict[str, object], object], tuple[list[PullRequestRef], bool] | None]

_PR_ID_KEYS = ("pullRequestId", "pull_request_id")
_REPOSITORY_KEYS = ("repositoryId", "repository_id", "repositoryName", "repository")
_PROJECT_KEYS = ("project", "projectName", "projectId")
_SOURCE_KEYS = ("sourceRefName", "sourceBranch", "source_branch")
_TARGET_KEYS = ("targetRefName", "targetBranch", "target_branch")
# Fields of a pull request update body; each one changes the pull request itself.
_CHANGE_KEYS = frozenset(
    {
        "title",
        "description",
        "status",
        "isDraft",
        "vote",
        "reviewers",
        "autoComplete",
        "autoCompleteSetBy",
        "completionOptions",
        "mergeOptions",
        "mergeStrategy",
        "deleteSourceBranch",
        "transitionWorkItems",
        "lastMergeSourceCommit",
        "labels",
        "workItemIds",
        "workItemRefs",
        *_TARGET_KEYS,
    }
)
_COMMENT_KEYS = frozenset({"content", "comment", "comments"})


def _text(arguments: Mapping[str, object], keys: tuple[str, ...]) -> str | None:
    """Return the first non-empty string value among *keys*, or ``None``."""
    for key in keys:
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _pr_id(arguments: Mapping[str, object]) -> int | None:
    """Return the pull request id an argument names, as an int, or ``None``."""
    for key in _PR_ID_KEYS:
        value = arguments.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        if isinstance(value, str) and value.isdecimal() and int(value) > 0:
            return int(value)
    return None


def azure_shaped(arguments: Mapping[str, object]) -> bool:
    """Whether the arguments name an Azure DevOps repository or pull request."""
    return any(key in arguments for key in (*_PR_ID_KEYS, *_REPOSITORY_KEYS))


def _call_kind(arguments: Mapping[str, object]) -> str | None:
    """Return ``"create"``, ``"change"``, ``"comment"``, or ``None`` for any other call."""
    if _pr_id(arguments) is None:
        creates = all(
            _text(arguments, keys) for keys in (_REPOSITORY_KEYS, ("title",), _SOURCE_KEYS)
        ) and bool(_text(arguments, _TARGET_KEYS))
        return "create" if creates else None
    if arguments.keys() & _COMMENT_KEYS:
        return "comment"
    if "threadId" in arguments:
        # A thread status change or a thread read; neither changes the pull request.
        return None
    nested = [value for value in arguments.values() if isinstance(value, Mapping)]
    if any(fields.keys() & _CHANGE_KEYS for fields in (arguments, *nested)):
        return "change"
    return None


def _pr_objects(result: object) -> list[Mapping[str, object]]:
    """Return the pull request objects in a result: bare, under ``pullRequest`` or ``value``."""
    found: list[Mapping[str, object]] = []
    for obj in result_objects(result):
        candidates: list[object] = [obj, obj.get("pullRequest")]
        listed = obj.get("value")
        if isinstance(listed, list):
            candidates.extend(listed[:100])
        for candidate in candidates:
            if not isinstance(candidate, Mapping):
                continue
            number = candidate.get("pullRequestId")
            if (
                isinstance(number, int)
                and not isinstance(number, bool)
                and isinstance(candidate.get("repository"), Mapping)
            ):
                found.append(candidate)
    return found


def _project_of(repository: Mapping[str, object]) -> Mapping[str, object]:
    """Return a repository's ``project``, else its ``projectReference``, else ``{}``."""
    for key in ("project", "projectReference"):
        project = repository.get(key)
        if isinstance(project, Mapping):
            return project
    return {}


def _names(fields: Mapping[str, object]) -> set[str]:
    """Return the lower-cased ``id`` and ``name`` of an object."""
    return {value.lower() for key in ("id", "name") if isinstance(value := fields.get(key), str)}


def _matches(obj: Mapping[str, object], arguments: Mapping[str, object]) -> bool:
    """Whether a pull request object is the one the arguments name, where they name one."""
    repository = obj.get("repository")
    if not isinstance(repository, Mapping):
        return False
    number = _pr_id(arguments)
    if number is not None and obj.get("pullRequestId") != number:
        return False
    named = _text(arguments, _REPOSITORY_KEYS)
    if named is not None and named.lower() not in _names(repository):
        return False
    project = _text(arguments, _PROJECT_KEYS)
    return project is None or project.lower() in _names(_project_of(repository))


def pr_reference(obj: Mapping[str, object]) -> PullRequestRef | None:
    """Return the PR of a pull request object as an Azure DevOps MCP server returns it.

    Its repository may carry ``projectReference`` instead of ``project`` and may lack a
    REST ``url``; the pull request's own REST ``url`` names the same organization or
    collection then.
    """
    # Imported here: patching the observer module imports this one.
    from omnigent.runner.git_providers import azure_devops_observer

    ref = azure_devops_observer.pr_from_object(obj)
    repository = obj.get("repository")
    if ref is not None or not isinstance(repository, Mapping):
        return ref
    filled = dict(repository)
    if "project" not in filled and (project := _project_of(repository)):
        filled["project"] = project
    if not isinstance(filled.get("url"), str) and isinstance(obj.get("url"), str):
        filled["url"] = obj["url"]
    if filled == repository:
        return None
    return azure_devops_observer.pr_from_object({**obj, "repository": filled})


def mcp_prs(
    tool_name: str,  # noqa: ARG001 - calls are judged by shape, not by tool name
    arguments: dict[str, object],
    result: object,
) -> tuple[list[PullRequestRef], bool] | None:
    """Read an Azure DevOps pull request MCP call on any server.

    :returns: ``(references, created)``; empty references for a comment or a result
        without an identifiable pull request; ``None`` when the call does not create
        or change an Azure DevOps pull request.
    """
    kind = _call_kind(arguments)
    if kind is None:
        return None
    if kind == "comment":
        return [], False
    created = kind == "create"
    candidates = [obj for obj in _pr_objects(result) if _matches(obj, arguments)]
    if created and len(candidates) != 1:
        # A create returns the one pull request it made; anything else is ambiguous.
        return [], True
    references = [ref for obj in candidates if (ref := pr_reference(obj)) is not None]
    return list({ref.url: ref for ref in references}.values()), created


def wrap_azure_mcp_prs(original: _McpPrs) -> _McpPrs:
    """Recognize Azure DevOps MCP pull request calls while a Server host is configured."""

    @functools.wraps(original)
    def recognize(
        tool_name: str, arguments: dict[str, object], result: object
    ) -> tuple[list[PullRequestRef], bool] | None:
        if azure_shaped(arguments) and server_support_enabled():
            return mcp_prs(tool_name, arguments, result)
        return original(tool_name, arguments, result)

    return recognize


def wrap_github_mcp_prs(original: _McpPrs) -> _McpPrs:
    """Leave an Azure DevOps call to the Azure DevOps hook when its tool has a GitHub name.

    The observer asks GitHub first, and GitHub claims tools such as ``create_pull_request``
    by name. A GitHub call names its ``owner``; an Azure DevOps call names a repository id.
    """

    @functools.wraps(original)
    def recognize(
        tool_name: str, arguments: dict[str, object], result: object
    ) -> tuple[list[PullRequestRef], bool] | None:
        answer = original(tool_name, arguments, result)
        if (
            answer is not None
            and "owner" not in arguments
            and azure_shaped(arguments)
            and server_support_enabled()
            and mcp_prs(tool_name, arguments, result) is not None
        ):
            return None
        return answer

    return recognize
