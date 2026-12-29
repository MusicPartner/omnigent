"""Azure DevOps Server repository, PR panel, REST and scheduled trigger seams."""

from __future__ import annotations

import functools
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

from omnigent._fork.patches import Patch, register

if TYPE_CHECKING:
    from omnigent.git_providers import Instances, ParsedPullRequest
    from omnigent.git_providers.azure_devops import AzureRepo
    from omnigent.runner.azure_devops_client import AzureToken
    from omnigent.runner.session_prs import PullRequestRef

_DESCRIPTOR = "omnigent.git_providers.azure_devops"
_PROVIDER = "omnigent.runner.git_providers.azure_devops"
_CLIENT = "omnigent.runner.azure_devops_client"


def _remote(original: Any, _module: Any) -> Any:
    from omnigent.git_providers.azure_devops_server import server_hosts, server_remote

    @functools.wraps(original)
    def parse(url: str, instances: Instances | None = None) -> AzureRepo | None:
        repo = original(url)
        if repo is None and instances is not None:
            return server_remote(url, server_hosts(instances))
        return repo

    return parse


def _pr_url(original: Any, _module: Any) -> Any:
    from omnigent.git_providers.azure_devops_server import server_pull_request_url

    @functools.wraps(original)
    def parse(url: str, instances: Instances | None = None) -> ParsedPullRequest | None:
        parsed = original(url)
        if parsed is None and instances is not None:
            return server_pull_request_url(url, instances)
        return parsed

    return parse


def _provider_remote(original: Any, _module: Any) -> Any:
    from omnigent.git_providers import ParsedRemote, host_of
    from omnigent.git_providers.azure_devops_server import server_hosts, server_remote

    @functools.wraps(original)
    def parse(self: Any, url: str, instances: Instances) -> ParsedRemote | None:
        parsed = original(self, url, instances)
        host = host_of(url)
        if parsed is not None or host is None or not self.matches_host(host, instances):
            return parsed
        repo = server_remote(url, server_hosts(instances))
        if repo is None or repo.base_url is None:
            return None
        return ParsedRemote(
            provider=self.id,
            host=urlsplit(repo.base_url).netloc,
            repository=f"{repo.org}/{repo.project}/{repo.repo}",
        )

    return parse


def _provider_pr_url(original: Any, _module: Any) -> Any:
    from omnigent.git_providers import host_of
    from omnigent.git_providers.azure_devops_server import server_pull_request_url

    @functools.wraps(original)
    def parse(self: Any, url: str, instances: Instances) -> ParsedPullRequest | None:
        parsed = original(self, url, instances)
        host = host_of(url)
        if parsed is not None or host is None or not self.matches_host(host, instances):
            return parsed
        return server_pull_request_url(url, instances)

    return parse


def _matches_host(original: Any, _module: Any) -> Any:
    from omnigent.git_providers.azure_devops_server import configured_server

    @functools.wraps(original)
    def matches(self: Any, host: str, instances: Instances) -> bool:
        return original(self, host, instances) or configured_server(host, instances) is not None

    return matches


def _reference_repo(original: Any, _module: Any) -> Any:
    from omnigent.git_providers.azure_devops_server import configured_server

    @functools.wraps(original)
    def resolve(reference: PullRequestRef) -> AzureRepo | None:
        repo = original(reference)
        if repo is None or reference.host == "dev.azure.com":
            return repo
        server = configured_server(reference.host)
        return replace(repo, base_url=server.base_url) if server else None

    return resolve


def _verify_accessible(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def verify(self: Any, root: str, reference: PullRequestRef) -> None:
        import httpx

        try:
            original(self, root, reference)
        except ValueError as exc:
            failure = exc.__cause__
            if not isinstance(failure, module._RestFailure) or failure.denied:
                raise
            # A server that fails to answer says nothing about the sign-in.
            if isinstance(failure.__cause__, httpx.HTTPError):
                message = f"Cannot reach the Azure DevOps server {reference.host} from the host"
            else:
                message = "Azure DevOps could not load the pull request. Try again shortly."
            raise ValueError(message) from failure

    return verify


def _evaluation_runs(original: Any, _module: Any) -> Any:
    @functools.wraps(original)
    def runs(evaluations: list[dict[str, Any]], repo: AzureRepo) -> list[dict[str, Any]]:
        results = original(evaluations, repo)
        if repo.base_url:
            for run in results:
                if run["url"]:
                    run["url"] = run["url"].replace("https://dev.azure.com", repo.base_url, 1)
        return results

    return runs


def _org_url(original: Any, _module: Any) -> Any:
    from omnigent.git_providers.azure_devops_server import configured_server

    @functools.wraps(original)
    def organization(api_url: str) -> str | None:
        try:
            parts = urlsplit(api_url)
        except ValueError:
            return None
        server = configured_server(parts.netloc)
        if server is None:
            return original(api_url)
        segments = parts.path.split("/")[1:]
        if parts.scheme != "https" or "_apis" not in segments:
            return None
        before = segments[: segments.index("_apis")]
        prefix = server.prefix.split("/") if server.prefix else []
        if (
            len(before) <= len(prefix)
            or [s.lower() for s in before[: len(prefix)]] != prefix
            or not before[len(prefix)]
        ):
            return None
        return f"{server.base_url}/{before[len(prefix)]}"

    return organization


def _client(original: Any, _module: Any) -> Any:
    from omnigent.git_providers.azure_devops_server import configured_server

    @functools.wraps(original)
    def client(
        self: Any, repo: AzureRepo, token: AzureToken, *, deadline: float | None = None
    ) -> Any:
        if not repo.base_url:
            return original(self, repo, token, deadline=deadline)
        from omnigent.runner.azure_devops_client import AzureDevOpsClient

        server = configured_server(urlsplit(repo.base_url).netloc)
        return AzureDevOpsClient(
            repo.org,
            token,
            base_url=repo.base_url,
            api_version=server.api_version if server else None,
            deadline=deadline,
            transport=self._transport,
        )

    return client


def _init(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def initialize(
        self: Any,
        org: str,
        token: AzureToken,
        *,
        base_url: str | None = None,
        api_version: str | None = None,
        **kwargs: Any,
    ) -> None:
        if base_url is not None and token.kind != "pat":
            raise module.AzureDevOpsError(
                0, "Azure DevOps Server accepts only a personal access token"
            )
        root = base_url.rstrip("/") if base_url else f"https://{module._ADO_HOST}"
        self._origin = module.httpx.URL(root)
        self._api_version = api_version or module._API_VERSION
        self._preview_api_version = f"{self._api_version.split('-')[0]}-preview.1"
        original(self, org, token, **kwargs)
        if base_url:
            self._client.base_url = f"{root}/{quote(org, safe='')}"

    return initialize


def _send(original: Any, module: Any) -> Any:
    @functools.wraps(original)
    def send(self: Any, *args: Any, api_version: str | None = None, **kwargs: Any) -> Any:
        if not api_version or api_version == module._API_VERSION:
            api_version = self._api_version
        elif api_version == module._PREVIEW_API_VERSION:
            api_version = self._preview_api_version
        return original(self, *args, api_version=api_version, **kwargs)

    return send


def _services(original: tuple[str, ...], _module: Any) -> tuple[str, ...]:
    return (*original[:3], "Azure DevOps", *original[3:])


register(
    Patch(
        _DESCRIPTOR,
        "parse_azure_devops_remote",
        _remote,
        "a50eddd1d3f74a16",
        "recognize remotes on explicitly configured servers",
    )
)
register(
    Patch(
        _DESCRIPTOR,
        "parse_azure_devops_pr_url",
        _pr_url,
        "53e87fdf7d2954f4",
        "recognize pull request URLs on explicitly configured servers",
    )
)
register(
    Patch(
        _DESCRIPTOR,
        "AzureDevOpsProvider.parse_remote_url",
        _provider_remote,
        "17abfe56c6916877",
        "describe remotes on configured servers",
    )
)
register(
    Patch(
        _DESCRIPTOR,
        "AzureDevOpsProvider.parse_pr_url",
        _provider_pr_url,
        "7f23e7e85dd5a8ac",
        "describe pull request URLs on configured servers",
    )
)
register(
    Patch(
        _DESCRIPTOR,
        "AzureDevOpsProvider.matches_host",
        _matches_host,
        "19ac9f6006bd0033",
        "claim configured server hosts",
    )
)
register(
    Patch(
        _PROVIDER,
        "_reference_repo",
        _reference_repo,
        "1b93826a5ca66735",
        "resolve PR references only on known hosts",
    )
)
register(
    Patch(
        _PROVIDER,
        "AzureDevOpsPullRequests.verify_accessible",
        _verify_accessible,
        "79aa79c9167dafa3",
        "name an unreachable server instead of the sign-in",
    )
)
register(
    Patch(
        _PROVIDER,
        "_evaluation_runs",
        _evaluation_runs,
        "a68a0f4d6ef08299",
        "link build results to the repository server",
    )
)
register(
    Patch(
        _PROVIDER,
        "AzureDevOpsPullRequests._client",
        _client,
        "c8e796bd2b47b535",
        "use the repository server and its configured API version",
    )
)
register(
    Patch(
        _CLIENT,
        "AzureDevOpsClient.__init__",
        _init,
        "36a26eeff7128b94",
        "bind a server client to its PAT and collection origin",
    )
)
register(
    Patch(
        _CLIENT,
        "AzureDevOpsClient._send",
        _send,
        "650d02cda8d3789b",
        "select the server's REST and preview versions",
    )
)
register(
    Patch(
        "omnigent.runner.git_providers.azure_devops_observer",
        "_org_url",
        _org_url,
        "9132caa0e922c4aa",
        "recognize server collections in REST URLs",
    )
)
register(
    Patch(
        "omnigent.server.scheduled.schedule",
        "TRIGGER_SERVICE_NAMES",
        _services,
        None,
        "recognize saved Azure DevOps triggers",
    )
)
