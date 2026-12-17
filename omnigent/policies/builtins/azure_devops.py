"""Built-in Azure DevOps access policy for MCP tools, ``git`` and ``az repos`` (fork).

One factory, :func:`azure_devops_policy`, gates three surfaces, on Azure DevOps Services
(``dev.azure.com``, ``*.visualstudio.com``) and on the Server hosts configured for the
``azure_devops_server`` feature:

- **MCP tools** of the configured Azure DevOps MCP servers (``mcp_servers``). Servers name
  their tools differently, so the arguments decide first: comment text, a vote, PR fields
  or work item updates make a call a write. A call whose arguments say nothing is a read
  or a write by the first verb in its name (``get``/``list``/``search`` versus
  ``create``/``update``/``complete``/``delete``); a call with neither asks. Writes ask by
  default (``ask_before_mcp_writes``).
- **git** remote commands: ``clone``/``fetch``/``pull``/``ls-remote`` are reads and
  ``push`` is a write, judged when the remote (the repository operand or ``--repo``) is an
  explicit Azure DevOps URL; a URL of another host is outside the policy. A remote alias
  such as ``origin`` cannot be resolved here, so a push to one asks before the force,
  delete and tag rules apply. A push whose options obscure the remote asks.
  ``url.<base>.insteadOf`` and ``pushInsteadOf`` rewrite a remote URL before git uses it: a
  push carrying one in ``-c``/``--config-env`` asks, a read through one is a read of an
  unknown repository, and a ``git config`` command that sets one asks. The policy cannot see
  rewrites (or remotes) already in the git configuration files or set through ``GIT_CONFIG_*``
  environment variables, so a literal URL of another host stays outside the policy.
- **az repos** commands: ``list``, ``show`` and ``pr checkout`` read; every other action
  writes. The repository comes from ``--org``, ``--project`` and ``--repository``; a
  command that names a pull request only by ``--id`` asks.

With ``write_branches`` set, a write whose branch is unknown asks: a pull request created
without a target branch, or completed or set to auto-complete without naming one.

Repositories match case-insensitively. An allowlist entry is a repository URL (Services or
Server) or ``project/repo``, which matches that repository in any organization or
collection. A URL entry matches only a call that names its organization: ``az repos`` without
``--org`` and MCP calls use a default organization the policy cannot see, so they ask. A call
must name the project to match; most MCP calls rely on the server's default project, so
their writes ask. The policy abstains while the ``azure_devops_server``
feature is off.

A proxy tool (``proxy_tools``, default ``run_tool``, ``call_tool`` and ``execute_tool``) that a
gateway MCP server exposes to run another tool by name is judged by that inner tool and its
arguments, as a direct call is. The inner name and arguments come from structured keys only; a
proxy call that names no inner tool asks.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from omnigent.git_providers import EnvInstances
from omnigent.git_providers.azure_devops import parse_azure_devops_remote
from omnigent.git_providers.azure_devops_server import server_support_enabled
from omnigent.policies.builtins._shell import (
    MAX_SHELL_NESTING,
    SHELL_TOOLS,
    UnsupportedShellSyntax,
    is_shell_interpreter,
    is_unresolved_invocation,
    real_invocation_tokens,
    spawns_gated_command_as_child,
    split_command_segments,
    unwrap_shell_command,
)
from omnigent.policies.builtins.github import (
    _ask,
    _deny,
    _git_subcommand_index,
    _normalize_branch,
    _parse_git_push_args,
    _unparsed_git_push,
    _worse,
)
from omnigent.policies.schema import PolicyEvent, PolicyResponse
from omnigent.policies.windows_wrappers import wrap_shell_gate

_DEFAULT_SERVERS = ("azure-devops", "azure_devops", "azuredevops", "ado")
_DEFAULT_PROXY_TOOLS = ("run_tool", "call_tool", "execute_tool")
# Argument keys a proxy call uses for the inner tool's name and its arguments.
_PROXY_NAME_KEYS = ("tool", "tool_name", "name")
_PROXY_ARGUMENT_KEYS = ("arguments", "args", "input", "tool_args")
_GATED_COMMAND = re.compile(r"\b(?:git|az)\b", re.IGNORECASE)
_GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_SERVICES_BASE = "https://dev.azure.com"

_REPOSITORY_KEYS = ("repositoryId", "repository_id", "repositoryName", "repository")
_PROJECT_KEYS = ("project", "projectName", "projectId")
_BRANCH_KEYS = ("targetRefName", "targetBranch", "branchName", "newBranchName", "refName")
# Argument fields that only a write carries: text, votes, PR fields and work item updates.
_WRITE_KEYS = frozenset(
    {
        "content",
        "comment",
        "comments",
        "text",
        "body",
        "title",
        "description",
        "vote",
        "isDraft",
        "reviewers",
        "autoComplete",
        "autoCompleteSetBy",
        "completionOptions",
        "mergeOptions",
        "mergeStrategy",
        "deleteSourceBranch",
        "lastMergeSourceCommit",
        "bypassPolicy",
        "updates",
        "operations",
        "document",
        "newContent",
        "changes",
        "refUpdates",
        "variables",
        "templateParameters",
    }
)
_READ_VERBS = frozenset(
    {"get", "list", "search", "find", "fetch", "query", "read", "count", "show", "download"}
)
_WRITE_VERBS = frozenset(
    {
        "create",
        "update",
        "delete",
        "remove",
        "add",
        "set",
        "complete",
        "abandon",
        "reactivate",
        "vote",
        "approve",
        "reject",
        "merge",
        "push",
        "commit",
        "queue",
        "run",
        "rerun",
        "retry",
        "cancel",
        "trigger",
        "start",
        "stop",
        "link",
        "unlink",
        "reply",
        "resolve",
        "assign",
        "edit",
        "write",
        "upload",
        "publish",
        "import",
        "rename",
        "move",
        "restore",
        "lock",
        "unlock",
        "close",
        "reopen",
    }
)
_DESTRUCTIVE_VERBS = frozenset({"delete", "destroy", "purge"})

_GIT_READS = frozenset({"clone", "fetch", "pull", "ls-remote"})
_AZ_GLOBAL_VALUE_OPTIONS = frozenset({"--output", "-o", "--query", "--subscription"})
_AZ_READ_ACTIONS = frozenset({"list", "show", "checkout"})
_TRUE = frozenset({"true", "yes", "on", "1"})
_FALSE = frozenset({"false", "no", "off", "0"})
_EMBEDDED_URL = re.compile(r"[a-z][a-z0-9+.\-]*://\S+", re.IGNORECASE)
# A `url.<base>.insteadOf` or `pushInsteadOf` key, as a `git config` operand or a `-c`,
# `--config` or `--config-env` value: git rewrites matching remote URLs to <base>.
_URL_REWRITE = re.compile(
    r"(?:-c|--config=|--config-env=)?url\..+\.(?:push)?insteadof(?:=|$)", re.IGNORECASE
)
# Options of clone/fetch/pull/ls-remote whose value never names the repository read.
_GIT_READ_NON_REPOSITORY_OPTIONS = frozenset(
    {"-o", "--server-option", "--origin", "-c", "--config"}
)
# Options of clone/fetch/pull/ls-remote that take the next token as their value.
_GIT_READ_VALUE_OPTIONS = frozenset(
    {
        "-o",
        "--origin",
        "-b",
        "--branch",
        "-u",
        "--upload-pack",
        "--reference",
        "--reference-if-able",
        "--separate-git-dir",
        "--depth",
        "--deepen",
        "--shallow-since",
        "--shallow-exclude",
        "-c",
        "--config",
        "--template",
        "-j",
        "--jobs",
        "--filter",
        "--server-option",
        "--bundle-uri",
        "--ref-format",
        "--revision",
        "--negotiation-tip",
        "--refmap",
        "--recurse-submodules-default",
        "--submodule-prefix",
        "-s",
        "--strategy",
        "-X",
        "--strategy-option",
        "--sort",
        "--cleanup",
    }
)


@dataclass(frozen=True)
class _Repo:
    """A repository, lower-cased; ``org`` and ``base`` are ``None`` when not known.

    :ivar base: ``https://dev.azure.com`` on Services, else the Server URL.
    :ivar org: The organization, or the collection on Server.
    """

    project: str
    repo: str
    org: str | None = None
    base: str | None = None

    def matches(self, entry: _Repo) -> bool | None:
        """Whether this repository is the one *entry* names.

        A ``project/repo`` entry matches in any organization. ``None`` when *entry* names an
        organization and this repository's organization is unknown.
        """
        if (self.project, self.repo) != (entry.project, entry.repo):
            return False
        if entry.org is None:
            return True
        if self.org is None:
            return None
        return (self.org, self.base) == (entry.org, entry.base)


def _remote_repo(url: str) -> _Repo | None:
    """Return the Azure DevOps repository of a Services or configured Server URL, or ``None``."""
    repo = parse_azure_devops_remote(url, EnvInstances())
    if repo is None:
        return None
    return _Repo(
        repo.project.lower(),
        repo.repo.lower(),
        repo.org.lower(),
        (repo.base_url or _SERVICES_BASE).lower(),
    )


def _entry_repo(entry: str) -> _Repo | None:
    """Return the repository an allowlist entry names: a URL or ``project/repo``."""
    if "://" in entry or "@" in entry:
        return _remote_repo(entry)
    project, separator, repo = entry.strip().partition("/")
    if not separator or not project or not repo or "/" in repo:
        return None
    return _Repo(project.lower(), repo.removesuffix(".git").lower())


def _named(project: str | None, repo: str | None, org: str | None = None) -> _Repo | None:
    """Return the repository names identify, or ``None`` when a name is missing or an id."""
    if not project or not repo or _GUID.fullmatch(project) or _GUID.fullmatch(repo):
        return None
    if org:
        return _remote_repo(f"{org.rstrip('/')}/{project}/_git/{repo}")
    return _Repo(project.lower(), repo.lower())


def _words(name: str) -> list[str]:
    """Split a tool name into lower-case words at ``_``, ``-``, ``.`` and camel case."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
    return [word for word in re.split(r"[_\-.]+", spaced.lower()) if word]


def _argument_layers(arguments: Mapping[str, Any]) -> list[Mapping[str, Any]]:  # type: ignore[explicit-any]
    """Return the arguments and each object nested one level down (``options`` and the like)."""
    return [arguments, *(value for value in arguments.values() if isinstance(value, Mapping))]


def _first_text(layers: list[Mapping[str, Any]], keys: tuple[str, ...]) -> str | None:  # type: ignore[explicit-any]
    for layer in layers:
        for key in keys:
            value = layer.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _proxied_call(arguments: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]] | None:  # type: ignore[explicit-any]
    """Return the inner tool name and arguments a proxy call runs, or ``None`` without a name.

    Missing inner arguments count as empty, so the inner tool is judged by its name alone.
    """
    names = [
        arguments[key].strip() for key in _PROXY_NAME_KEYS if isinstance(arguments.get(key), str)
    ]
    name = next((candidate for candidate in names if candidate), None)
    if name is None:
        return None
    inner = next(
        (
            arguments[key]
            for key in _PROXY_ARGUMENT_KEYS
            if isinstance(arguments.get(key), Mapping)
        ),
        {},
    )
    return name, inner


def _classify_mcp(canonical: str, arguments: Mapping[str, Any]) -> tuple[str, bool]:  # type: ignore[explicit-any]
    """Return ``("read" | "write" | "unknown", destructive)`` for an MCP call."""
    layers = _argument_layers(arguments)
    verb = next((w for w in _words(canonical) if w in _READ_VERBS | _WRITE_VERBS), None)
    # A pull request body, top-level or nested, carries the flag in its completion options.
    completion = [
        options
        for layer in layers
        if isinstance(options := layer.get("completionOptions"), Mapping)
    ]
    removes_branch = any(
        str(layer.get("deleteSourceBranch")).lower() in _TRUE for layer in [*layers, *completion]
    )
    destructive = verb in _DESTRUCTIVE_VERBS or removes_branch
    if any(layer.keys() & _WRITE_KEYS for layer in layers) or verb in _WRITE_VERBS:
        return "write", destructive
    return ("read" if verb in _READ_VERBS else "unknown"), False


def _option(arguments: list[str], *names: str) -> str | None:
    """Return the last value of ``--name value`` or ``--name=value``, as ``az`` reads options."""
    value = None
    index = 0
    while index < len(arguments):
        name, separator, attached = arguments[index].partition("=")
        if name in names:
            if separator:
                value = attached
            elif index + 1 < len(arguments):
                index += 1
                value = arguments[index]
        index += 1
    return value


def _executable(token: str) -> str:
    """Return a command's name without its directory or Windows extension."""
    name = token.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    for suffix in (".exe", ".cmd", ".bat"):
        name = name.removesuffix(suffix)
    return name


def _looks_like_url(token: str) -> bool:
    """Whether a git operand is a URL or scp-style remote rather than a remote alias."""
    return "://" in token or re.match(r"^[\w.\-]+@[\w.\-]+:", token) is not None


def _embedded_repos(arguments: list[str]) -> list[_Repo]:
    """Return the Azure DevOps repositories any argument names, option values included."""
    repos = []
    for token in arguments:
        value = token.partition("=")[2] if token.startswith("-") else token
        embedded = _EMBEDDED_URL.search(value)
        repo = _remote_repo(value) or (_remote_repo(embedded.group(0)) if embedded else None)
        if repo is not None:
            repos.append(repo)
    return repos


def _repository_tokens(arguments: list[str]) -> list[str]:
    """Return the read arguments without the values of options that never name a repository."""
    tokens = []
    skip_value = False
    for token in arguments:
        if skip_value:
            skip_value = False
            continue
        skip_value = token in _GIT_READ_NON_REPOSITORY_OPTIONS
        option = token.partition("=")[0]
        if option not in _GIT_READ_NON_REPOSITORY_OPTIONS and token[:2] not in {"-o", "-c"}:
            tokens.append(token)
    return tokens


def _git_read_remote(arguments: list[str]) -> str | None:
    """Return the repository operand of ``clone``/``fetch``/``pull``/``ls-remote``."""
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token == "--":
            return arguments[index + 1] if index + 1 < len(arguments) else None
        if not token.startswith("-") or token == "-":
            return token
        index += 2 if token in _GIT_READ_VALUE_OPTIONS else 1
    return None


def _pull_request_lands(canonical: str, layers: list[Mapping[str, Any]]) -> bool:  # type: ignore[explicit-any]
    """Whether an MCP write creates or completes a pull request, landing on its target."""
    words = _words(canonical)
    verb = next((word for word in words if word in _READ_VERBS | _WRITE_VERBS), None)
    creates = verb == "create" and (words[-2:] == ["pull", "request"] or words[-1] == "pr")
    completes = verb in {"complete", "merge"} or any(
        str(layer.get("status")).lower() == "completed"
        or str(layer.get("autoComplete")).lower() in _TRUE
        or bool(layer.get("autoCompleteSetBy"))
        for layer in layers
    )
    return creates or completes


def _flag_on(arguments: list[str], name: str) -> bool:
    """Whether an ``az`` three-state flag is on: given bare or with a value other than false."""
    present = any(token == name or token.startswith(f"{name}=") for token in arguments)
    return present and str(_option(arguments, name)).lower() not in _FALSE


def _azure_devops_policy(
    *,
    read_all: bool = True,
    read_repos: list[str] | None = None,
    write_repos: list[str] | None = None,
    write_branches: list[str] | None = None,
    allow_destructive: bool = False,
    deny_tag_push: bool = True,
    deny_force_push: bool = True,
    ask_before_mcp_writes: bool = True,
    mcp_servers: list[str] | None = None,
    proxy_tools: list[str] | None = None,
    shell_tools: list[str] | None = None,
    deny_reason: str = "Azure DevOps operation blocked by policy.",
) -> Callable[[PolicyEvent], PolicyResponse | None]:
    """Allow Azure DevOps reads and writes on selected repositories and branches.

    :param read_all: Allow reads of every repository. When ``False``, reads are limited to
        ``read_repos`` and a read whose repository is unknown asks.
    :param read_repos: Readable repositories when ``read_all`` is ``False``, e.g.
        ``["https://dev.azure.com/org/project/_git/repo", "project/repo"]``.
    :param write_repos: Repositories the agent may write to, in the same forms.
    :param write_branches: Branches a push, a PR target or a ref change may name; empty
        means any branch of an allowed repository.
    :param allow_destructive: Let deletes (repository, ref, source branch on completion)
        through the write checks; denied by default.
    :param deny_tag_push: Deny pushes that update tags.
    :param deny_force_push: Deny force pushes.
    :param ask_before_mcp_writes: Ask before an MCP write the allowlists permit.
    :param mcp_servers: Names of the Azure DevOps MCP servers, whose tools appear as
        ``mcp__<name>__<tool>`` or ``<name>__<tool>``; defaults to ``azure-devops``,
        ``azure_devops``, ``azuredevops`` and ``ado``.
    :param proxy_tools: Canonical names (after the server prefix) of MCP tools that run another
        tool named in their arguments; matched case-insensitively on the last ``__`` segment.
        Defaults to ``run_tool``, ``call_tool`` and ``execute_tool``.
    :param shell_tools: Shell tools whose ``command`` is inspected; defaults to every
        harness's shell tool.
    :param deny_reason: Prefix of DENY reasons.
    :returns: A policy returning DENY, ASK, or ``None`` to abstain.
    """
    entries = [*(read_repos or []), *(write_repos or [])]
    if any(not isinstance(entry, str) or not entry.strip() for entry in entries):
        raise ValueError("azure_devops_policy: repository entries must be non-empty strings")
    if proxy_tools is not None and any(
        not isinstance(name, str) or not name.strip() for name in proxy_tools
    ):
        raise ValueError("azure_devops_policy: proxy tool names must be non-empty strings")
    allowed_branches = frozenset(_normalize_branch(branch) for branch in write_branches or [])
    prefixes = tuple(
        prefix.lower()
        for server in (mcp_servers if mcp_servers is not None else _DEFAULT_SERVERS)
        for prefix in (f"mcp__{server}__", f"{server}__")
    )
    proxy_names = frozenset(
        name.strip().lower()
        for name in (proxy_tools if proxy_tools is not None else _DEFAULT_PROXY_TOOLS)
    )
    tools = SHELL_TOOLS if shell_tools is None else frozenset(shell_tools)

    def allowed(repo: _Repo, values: list[str] | None) -> bool | None:
        """Whether an entry names *repo*; ``None`` if one would with a known organization."""
        # Entries resolve now: Server URLs count only while their host is configured.
        results = {
            repo.matches(entry)
            for value in values or []
            if (entry := _entry_repo(value)) is not None
        }
        return True if True in results else (None if None in results else False)

    def unknown_organization(repo: _Repo, what: str) -> PolicyResponse:
        return _ask(
            f"{what} does not name the organization of {repo.project}/{repo.repo}, which "
            "the allowlist names only with its organization. Approve?"
        )

    def gate_read(repo: _Repo | None, what: str) -> PolicyResponse | None:
        if read_all:
            return None
        if repo is None:
            return _ask(f"Reads are limited to configured repositories; {what} names none.")
        permitted = allowed(repo, read_repos)
        if permitted is None:
            return unknown_organization(repo, what)
        if permitted:
            return None
        return _deny(f"{deny_reason} Reading {repo.project}/{repo.repo} is not permitted.")

    def gate_write(
        repo: _Repo | None, branches: set[str], *, branch_known: bool, what: str
    ) -> PolicyResponse | None:
        if repo is None:
            return _ask(f"The repository {what} writes to could not be determined. Approve?")
        permitted = allowed(repo, write_repos)
        if permitted is False:
            return _deny(f"{deny_reason} Writing to {repo.project}/{repo.repo} is not permitted.")
        if allowed_branches and branches - allowed_branches:
            return _deny(
                f"{deny_reason} Writes are limited to branches {sorted(allowed_branches)}; "
                f"{what} names {sorted(branches - allowed_branches)}."
            )
        if permitted is None:
            return unknown_organization(repo, what)
        if allowed_branches and not branch_known:
            return _ask(f"The branch {what} writes to could not be determined. Approve?")
        return None

    def check_mcp(raw_tool: str, arguments: Mapping[str, Any]) -> PolicyResponse | None:  # type: ignore[explicit-any]
        lowered = raw_tool.lower()
        prefix = next((p for p in prefixes if lowered.startswith(p)), None)
        if prefix is None:
            return None
        canonical = raw_tool[len(prefix) :]
        label = repr(raw_tool)
        if canonical.rsplit("__", 1)[-1].lower() in proxy_names:
            proxied = _proxied_call(arguments)
            if proxied is None:
                return _ask(f"Azure DevOps proxy {raw_tool!r} names no tool to run. Approve?")
            canonical, arguments = proxied
            label = f"{raw_tool!r} running {canonical!r}"
        kind, destructive = _classify_mcp(canonical, arguments)
        layers = _argument_layers(arguments)
        repo = _named(_first_text(layers, _PROJECT_KEYS), _first_text(layers, _REPOSITORY_KEYS))
        if kind == "unknown":
            return _ask(f"Azure DevOps tool {label} could not be classified. Approve?")
        if kind == "read":
            return gate_read(repo, label)
        branches = {
            branch
            for layer in layers
            for key in _BRANCH_KEYS
            if isinstance(value := layer.get(key), str) and (branch := _normalize_branch(value))
        }
        # A pull request that is created or completed without a named target lands on a
        # branch the call does not show (the default branch on creation).
        target = _first_text(layers, ("targetRefName", "targetBranch"))
        branch_known = target is not None or not _pull_request_lands(canonical, layers)
        # A delete is denied in any repository, as for az repos.
        if destructive and not allow_destructive:
            return _deny(f"{deny_reason} Destructive tool {label} is not permitted.")
        decision = gate_write(repo, branches, branch_known=branch_known, what=label)
        if decision is not None:
            return decision
        if ask_before_mcp_writes:
            return _ask(f"Azure DevOps write {label} needs approval.")
        return None

    def check_git(tokens: list[str]) -> PolicyResponse | None:
        try:
            index = _git_subcommand_index(tokens)
        except ValueError:
            return _ask("Unsupported git global options need approval.")
        if index is None:
            return None
        subcommand, arguments = tokens[index], tokens[index + 1 :]
        # A URL rewrite can turn the literal remote into any Azure DevOps repository.
        rewritten = any(_URL_REWRITE.match(token) for token in tokens[1:])
        if subcommand == "config":
            reads = arguments[:1] in (["get"], ["list"]) or any(
                token in {"-l", "--list"} or token.startswith("--get") for token in arguments
            )
            if rewritten and not reads:
                return _ask("git config sets a url.<base>.insteadOf rewrite. Approve?")
            return None
        if subcommand in _GIT_READS:
            # Every Azure DevOps URL that may name the repository is judged, so a misread
            # operand cannot hide one.
            repos = _embedded_repos(_repository_tokens(arguments))
            decision: PolicyResponse | None = None
            for named in repos:
                decision = _worse(decision, gate_read(named, f"git {subcommand}"))
            if rewritten:
                return _worse(decision, gate_read(None, f"git {subcommand} with a URL rewrite"))
            if repos:
                return decision
            operand = _git_read_remote(arguments)
            if operand is not None and _looks_like_url(operand):
                # An explicit remote of another host is outside this policy.
                return None
            return gate_read(None, f"git {subcommand}")
        if subcommand != "push":
            return None
        parsed = _parse_git_push_args(arguments)
        remote: str | None = None
        if parsed is None:
            # Options obscure the remote: judge every Azure DevOps URL, then ask.
            repos = _embedded_repos(arguments)
            unparsed = _unparsed_git_push(arguments)
            force, delete, tag = unparsed.force_push, unparsed.destructive, unparsed.tag_push
            refspecs: list[str] = []
            bulk = True
        else:
            remote, refspecs, flags = parsed
            repo = _remote_repo(remote) if remote is not None else None
            if remote is not None and _looks_like_url(remote) and repo is None and not rewritten:
                # An explicit remote of another host is outside this policy.
                return None
            repos = [repo] if repo is not None else []
            force = bool(
                flags & {"--force", "-f", "--force-with-lease", "--force-if-includes", "--mirror"}
            )
            delete = bool(flags & {"--delete", "-d", "--mirror", "--prune"})
            tag = bool(flags & {"--tags", "--follow-tags", "--mirror"})
            bulk = bool(flags & {"--all", "--branches", "--mirror", "--prune"}) or not refspecs
        branches: set[str] = set()
        pending = iter(refspecs)
        for refspec in pending:
            if refspec == "tag":
                # `tag <name>` pushes refs/tags/<name>.
                tag = True
                next(pending, None)
                continue
            force = force or refspec.startswith("+")
            source, _, destination = refspec.lstrip("+").partition(":")
            if not source and not destination:
                # `:` pushes every branch that exists on both sides.
                bulk = True
                continue
            delete = delete or not source
            destination = destination or source
            if destination.startswith("refs/tags/"):
                tag = True
            elif branch := _normalize_branch(destination):
                branches.add(branch)
        if not repos:
            # A remote alias may point anywhere, so the Azure DevOps rules cannot apply yet.
            kinds = [
                kind
                for kind, present in (("force", force), ("delete", delete), ("tag", tag))
                if present
            ]
            detail = f" ({', '.join(kinds)})" if kinds else ""
            target = repr(remote) if remote is not None else "an unresolved remote"
            return _ask(
                f"git push{detail} to {target} could not be matched to an Azure DevOps "
                "repository. Approve?"
            )
        if force and deny_force_push:
            return _deny(f"{deny_reason} Force pushes are not permitted.")
        if delete and not allow_destructive:
            return _deny(f"{deny_reason} Deleting remote refs is not permitted.")
        if tag and deny_tag_push:
            return _deny(f"{deny_reason} Tag pushes are not permitted.")
        unresolved = bulk or "HEAD" in branches
        decision = None
        for target_repo in repos:
            decision = _worse(
                decision,
                gate_write(target_repo, branches, branch_known=not unresolved, what="git push"),
            )
        if parsed is None or rewritten:
            return _worse(decision, _ask("git push options obscure its remote. Approve?"))
        return decision

    def check_az(tokens: list[str]) -> PolicyResponse | None:
        index = 1
        while index < len(tokens) and tokens[index].startswith("-"):
            index += 2 if tokens[index] in _AZ_GLOBAL_VALUE_OPTIONS else 1
        if tokens[index : index + 1] != ["repos"]:
            return None
        rest = tokens[index + 1 :]
        words = []
        for token in rest:
            if token.startswith("-"):
                break
            words.append(token)
        options = rest[len(words) :]
        if not words or {"--help", "-h"} & set(options):
            return None
        command = " ".join(["az", "repos", *words])
        repository = _option(options, "--repository", "-r")
        if words == ["create"]:
            repository = _option(options, "--name")
        repo = _named(
            _option(options, "--project", "-p"),
            repository,
            _option(options, "--org", "--organization"),
        )
        if words[-1] in _AZ_READ_ACTIONS:
            return gate_read(repo, command)
        branches = set()
        for name in ("--target-branch", "-t", "--default-branch"):
            if (value := _option(options, name)) and (branch := _normalize_branch(value)):
                branches.add(branch)
        if words[0] == "ref" and (value := _option(options, "--name")):
            branches.add(_normalize_branch(value))
        removes = _flag_on(options, "--delete-source-branch")
        if (words[-1] == "delete" or removes) and not allow_destructive:
            return _deny(f"{deny_reason} `{command}` deletes and is not permitted.")
        # Ref commands, PR creation and PR completion land on a branch; without one named
        # (a PR without --target-branch targets the default branch) the branch is unknown.
        completes = str(_option(options, "--status")).lower() == "completed" or _flag_on(
            options, "--auto-complete"
        )
        lands = words[0] == "ref" or (words[0] == "pr" and (words[1:2] == ["create"] or completes))
        return gate_write(
            repo, branches, branch_known=not lands or bool(branches), what=f"`{command}`"
        )

    def check_shell(command: str, depth: int = 0) -> PolicyResponse | None:
        if depth > MAX_SHELL_NESTING:
            return _ask("Azure DevOps policy cannot inspect further nested shell commands.")
        decision: PolicyResponse | None = None
        try:
            segments = split_command_segments(command)
        except UnsupportedShellSyntax as error:
            segments = error.completed_segments
            if _GATED_COMMAND.search(command):
                decision = _ask("Azure DevOps policy cannot fully inspect this shell syntax.")
        for segment in segments:
            try:
                tokens = real_invocation_tokens(shlex.split(segment))
            except ValueError:
                if _GATED_COMMAND.search(segment):
                    decision = _worse(decision, _ask("Could not parse a git/az command."))
                continue
            if not tokens:
                continue
            if is_unresolved_invocation(tokens) or spawns_gated_command_as_child(tokens):
                if _GATED_COMMAND.search(segment):
                    decision = _worse(decision, _ask("A git/az invocation is unresolved."))
                continue
            inner = unwrap_shell_command(tokens)
            if inner is not None:
                decision = _worse(decision, check_shell(inner, depth + 1))
            elif is_shell_interpreter(tokens):
                if _GATED_COMMAND.search(command):
                    decision = _worse(
                        decision, _ask("A shell program near git/az needs approval.")
                    )
            elif (name := _executable(tokens[0])) == "git":
                decision = _worse(decision, check_git(["git", *tokens[1:]]))
            elif name == "az":
                decision = _worse(decision, check_az(["az", *tokens[1:]]))
        return decision

    def evaluate(event: PolicyEvent) -> PolicyResponse | None:
        if event.get("type") != "tool_call":
            return None
        data = event.get("data")
        if not isinstance(data, dict) or not isinstance(raw_tool := data.get("name"), str):
            return None
        arguments = data.get("arguments")
        arguments = arguments if isinstance(arguments, dict) else {}
        if raw_tool in tools:
            command = arguments.get("command")
            if not isinstance(command, str) or not _GATED_COMMAND.search(command):
                return None
            return check_shell(command) if server_support_enabled() else None
        if not raw_tool.lower().startswith(prefixes) or not server_support_enabled():
            return None
        return check_mcp(raw_tool, arguments)

    return evaluate


# PowerShell, cmd and Windows wrapper forms of the same commands.
azure_devops_policy = wrap_shell_gate(_azure_devops_policy)


POLICY_REGISTRY: list[dict[str, Any]] = [  # type: ignore[explicit-any]
    {
        "handler": "omnigent.policies.builtins.azure_devops.azure_devops_policy",
        "kind": "factory",
        "name": "Azure DevOps Repo & Branch Access",
        "description": (
            "Controls Azure DevOps access (Services and configured Server hosts) across "
            "Azure DevOps MCP tools, git remote commands and az repos commands. Reads are open "
            "unless read_all is false; writes are limited to write_repos and write_branches, "
            "and MCP writes ask by default. Needs the azure_devops_server feature."
        ),
        "params_schema": {
            "type": "object",
            "properties": {
                "read_all": {
                    "type": "boolean",
                    "default": True,
                    "description": "Allow all reads. When false, limit reads to read_repos.",
                },
                "read_repos": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Repository URLs or project/repo readable when read_all "
                    "is false.",
                },
                "write_repos": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Repository URLs or project/repo the agent may write to.",
                },
                "write_branches": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Branches writable within an allowed repository. Empty = any.",
                },
                "allow_destructive": {
                    "type": "boolean",
                    "default": False,
                    "description": "Allow deletes (repositories, refs, source branches).",
                },
                "deny_tag_push": {
                    "type": "boolean",
                    "default": True,
                    "description": "Deny pushes that update tags.",
                },
                "deny_force_push": {
                    "type": "boolean",
                    "default": True,
                    "description": "Deny force pushes.",
                },
                "ask_before_mcp_writes": {
                    "type": "boolean",
                    "default": True,
                    "description": "Ask before an MCP write that the allowlists permit.",
                },
                "mcp_servers": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Azure DevOps MCP server names (default: azure-devops, "
                    "azure_devops, azuredevops, ado).",
                },
                "proxy_tools": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "MCP tool names that run another tool named in their "
                    "arguments, judged by that tool (default: run_tool, call_tool, execute_tool).",
                },
                "shell_tools": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Shell tools whose command is inspected (default: every "
                    "harness's shell tool).",
                },
                "deny_reason": {
                    "type": "string",
                    "default": "Azure DevOps operation blocked by policy.",
                    "description": "Prefix for DENY explanations.",
                },
            },
        },
    },
]
