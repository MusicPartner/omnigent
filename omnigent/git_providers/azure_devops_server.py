"""Configured Azure DevOps Server (on-premises) hosts and their repository path layout.

Hosts come from ``OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS`` and, on a runner, from the list
the server stamped at launch (``azure_devops_server_config``). Each entry is
``host[:port][/prefix][@api-version]``, for example ``devops.example.com/tfs@7.1``. The
optional prefix is the virtual directory in front of the collection. Hosts count only while the
``azure_devops_server`` release feature is on (default off). Standard library only at import.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import quote, urlsplit

from omnigent.git_providers import EnvInstances, Instances, ParsedPullRequest
from omnigent.git_providers.azure_devops_server_config import server_stamp
from omnigent.git_providers.gitlab import instance_authority

if TYPE_CHECKING:
    from omnigent.git_providers.azure_devops import AzureRepo

PROVIDER_ID = "azure_devops"
# Azure DevOps Services hosts are never Server hosts.
_SERVICES_HOSTS = frozenset({"dev.azure.com", "ssh.dev.azure.com", "vs-ssh.visualstudio.com"})
_API_VERSION = re.compile(r"[0-9]+\.[0-9]+(?:-preview(?:\.[0-9]+)?)?")
_PREFIX_SEGMENT = re.compile(r"[a-z0-9._-]+")


@dataclass(frozen=True)
class ServerHost:
    """One configured Azure DevOps Server.

    :ivar authority: ``host`` or ``host:port`` (port 443 is dropped), lower-case.
    :ivar prefix: Virtual directory before the collection, e.g. ``tfs``; empty when none.
    :ivar api_version: Per-host REST api-version, or ``None`` for the client default.
    """

    authority: str
    prefix: str = ""
    api_version: str | None = None

    @property
    def hostname(self) -> str:
        """The host without a port."""
        return self.authority.rpartition(":")[0] if self._has_port else self.authority

    @property
    def _has_port(self) -> bool:
        return not self.authority.endswith("]") and ":" in self.authority

    @property
    def base_url(self) -> str:
        """``https://authority[/prefix]``, the URL the collection name is appended to."""
        return f"https://{self.authority}" + (f"/{self.prefix}" if self.prefix else "")


def parse_server_entry(entry: str) -> ServerHost | None:
    """Parse one host entry, or return ``None`` when invalid or an Azure DevOps Services host."""
    value, _, version = entry.strip().lower().partition("@")
    if version and _API_VERSION.fullmatch(version) is None:
        return None
    authority_part, _, prefix = value.partition("/")
    authority = instance_authority(authority_part)
    prefix = prefix.strip("/")
    if authority is None or authority.partition(":")[0] in _SERVICES_HOSTS:
        return None
    if prefix and not all(_PREFIX_SEGMENT.fullmatch(part) for part in prefix.split("/")):
        return None
    return ServerHost(authority, prefix, version or None)


def server_support_enabled() -> bool:
    """Whether the ``azure_devops_server`` release feature is on in this process.

    A feature this process's environment names wins; otherwise the server's value applies
    when the server stamped one at launch.
    """
    # Imported here so the descriptor module still imports only the standard library.
    from omnigent.server.feature_flags import Feature, FeatureIntent, resolve_feature_flags

    flags = resolve_feature_flags()
    stamp = server_stamp()
    if stamp is not None and flags.intent(Feature.AZURE_DEVOPS_SERVER) is FeatureIntent.AUTOMATIC:
        return stamp.enabled
    return flags.enabled(Feature.AZURE_DEVOPS_SERVER)


def server_hosts(instances: Instances) -> tuple[ServerHost, ...]:
    """Return the configured Server hosts, sorted for a stable order.

    The union of this process's own list and the list the server stamped at launch. Empty
    while the ``azure_devops_server`` feature is off, so every caller sees Azure DevOps
    Services only.
    """
    stamp = server_stamp()
    entries = instances.hosts_for(PROVIDER_ID) | frozenset(stamp.entries if stamp else ())
    parsed = (parse_server_entry(entry) for entry in entries)
    found = tuple(sorted((s for s in parsed if s is not None), key=lambda s: s.authority))
    # Resolve the flag only when a host is configured, so Services-only setups pay nothing.
    return found if found and server_support_enabled() else ()


def listed_by_this_host(authority: str, instances: Instances) -> bool:
    """Whether this machine's own host list names the Server at *authority*.

    Only the process's own ``OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS`` counts, never
    the list the Omnigent server stamped at launch.

    :param authority: The Server's ``host[:port]``, e.g. ``"tfs.example.com:8443"``.
    :param instances: This process's configured instances, e.g. ``EnvInstances()``.
    """
    own = (parse_server_entry(entry) for entry in instances.hosts_for(PROVIDER_ID))
    listed = tuple(server for server in own if server is not None)
    return any(server.authority == authority.lower() for server in listed)


def find_server(servers: tuple[ServerHost, ...], host: str) -> ServerHost | None:
    """Return the server named by ``host`` (an authority, or a bare host such as an SSH host).

    A bare host matches only when exactly one configured server uses it.
    """
    host = host.lower()
    exact = [s for s in servers if s.authority == host]
    if exact:
        return exact[0]
    bare = [s for s in servers if s.hostname == host]
    return bare[0] if len(bare) == 1 else None


def repo_from_segments(server: ServerHost, segments: list[str]) -> tuple[str, str, str] | None:
    """Read ``(collection, project, repo)`` from decoded path segments of a Server remote.

    The segments start with the server's prefix, then ``collection/project/_git/repo`` or
    ``collection/_git/repo`` (the project's default repository).
    """
    prefix = server.prefix.split("/") if server.prefix else []
    if [part.lower() for part in segments[: len(prefix)]] != prefix:
        return None
    rest = segments[len(prefix) :]
    if len(rest) == 3 and rest[1].lower() == "_git":
        return rest[0], rest[2], rest[2]
    if len(rest) == 4 and rest[2].lower() == "_git":
        return rest[0], rest[1], rest[3]
    return None


def pr_url(base_url: str, collection: str, project: str, repo: str, number: int) -> str:
    """Return the canonical, lower-cased web URL of a Server pull request."""
    names = [quote(name.lower(), safe="") for name in (collection, project, repo)]
    return f"{base_url}/{names[0]}/{names[1]}/_git/{names[2]}/pullrequest/{number}"


def configured_server(host: str, instances: Instances | None = None) -> ServerHost | None:
    """Match a configured authority using the caller's instances or the runner environment."""
    return find_server(server_hosts(EnvInstances() if instances is None else instances), host)


def server_remote(url: str, servers: tuple[ServerHost, ...]) -> AzureRepo | None:
    """Parse an HTTPS, ``ssh://``, or scp-style remote of a configured Server, or ``None``."""
    from omnigent.git_providers.azure_devops import _SCP_REMOTE, AzureRepo, _remote_path, _segments

    candidate = url.strip()
    scp = _SCP_REMOTE.match(candidate)
    try:
        if scp is not None:
            host, path, scheme = scp["host"], scp["path"], "ssh"
        else:
            parts = urlsplit(candidate)
            host = parts.hostname or ""
            path, scheme = parts.path, parts.scheme
            if parts.query or parts.fragment or scheme not in {"https", "ssh"}:
                return None
            if scheme == "https":
                host = parts.netloc.rpartition("@")[2]
    except ValueError:
        return None
    server = find_server(servers, host)
    segments = _segments(_remote_path(path))
    if server is None or segments is None:
        return None
    located = repo_from_segments(server, segments)
    return None if located is None else AzureRepo(*located, base_url=server.base_url)


def repo_pr_url(repo: AzureRepo, pr_id: int) -> str:
    """Return the canonical PR URL of *repo*, on its Server when it has one."""
    from omnigent.git_providers.azure_devops import canonical_pr_url

    if repo.base_url is None:
        return canonical_pr_url(repo.org, repo.project, repo.repo, pr_id)
    return pr_url(repo.base_url, repo.org, repo.project, repo.repo, pr_id)


def server_pull_request(
    server: ServerHost, repo_path: list[str], number: str
) -> ParsedPullRequest | None:
    """Normalize a PR on a configured Server; the identity is ``collection/project/repo``."""
    located = repo_from_segments(server, repo_path)
    try:
        pr_id = int(number)
    except ValueError:
        return None
    if located is None:
        return None
    return ParsedPullRequest(
        provider=PROVIDER_ID,
        host=server.authority,
        repository="/".join(located).lower(),
        number=pr_id,
        url=pr_url(server.base_url, *located, pr_id),
    )


def server_pull_request_url(url: str, instances: Instances) -> ParsedPullRequest | None:
    """Normalize an HTTPS PR URL on a configured Server (which may carry a port), or ``None``."""
    from omnigent.git_providers.azure_devops import _PR_NUMBER, _segments

    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme != "https" or "@" in parts.netloc:
        return None
    server = configured_server(parts.netloc, instances)
    segments = _segments(parts.path.removeprefix("/").removesuffix("/"))
    if server is None or segments is None or len(segments) < 2:
        return None
    *repo_path, marker, number = segments
    if marker.lower() != "pullrequest" or _PR_NUMBER.fullmatch(number) is None:
        return None
    return server_pull_request(server, repo_path, number)
