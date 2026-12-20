"""Use the PAT that ``az devops login`` keeps in the OS credential store (fork).

The azure-devops CLI extension stores a PAT through ``keyring`` under the service
``azdevops-cli:<organization key>`` (or ``azdevops-cli: default`` when no organization
was given), username ``Personal Access Token``. Omnigent reads it on each use and never
writes, caches, logs or prints it.

A per-organization PAT goes only to the organization it was stored for. The default PAT
goes to ``dev.azure.com`` and to Azure DevOps Server hosts this machine lists in its own
``OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS``. Behind the ``azure_devops_server`` release
feature, read on each call. Installed by :mod:`omnigent._fork.azure_devops_cli_login`.

:func:`resolve_server_token` holds the other Server credential rules, so the upstream REST
client imports nothing from :mod:`omnigent.git_providers`.
"""

from __future__ import annotations

import functools
import logging
import os
from typing import TYPE_CHECKING
from urllib.parse import quote, urlparse, urlsplit

if TYPE_CHECKING:
    from collections.abc import Callable

    from omnigent.git_providers.azure_devops import AzureRepo

    # The provider loads the REST client lazily; so does this module.
    from omnigent.runner.azure_devops_client import AzureToken

    TokenResolver = Callable[[AzureRepo | None], AzureToken | None]

_logger = logging.getLogger(__name__)

_SERVICE_PREFIX = "azdevops-cli:"
_DEFAULT_SERVICE = "azdevops-cli: default"
_USERNAME = "Personal Access Token"
_SERVICES_ORIGIN = "https://dev.azure.com"
# A PAT for Azure DevOps Server only, set on the host. @deprecated, remove in 0.27.0.
_SERVER_PAT_ENV = "OMNIGENT_AZURE_DEVOPS_SERVER_PAT"


def normalize_url_for_key(url: str) -> str:
    """Return the credential key the azure-devops extension derives from an organization URL.

    Mirrors ``normalize_url_for_key`` in the extension's ``_credentials.py``: the scheme and
    network location in lower case, plus the first path segment unless the URL names a
    ``visualstudio.com`` host. A Server URL with a virtual directory keys on the directory,
    so ``https://host/tfs/Collection`` becomes ``https://host/tfs``.

    :param url: An organization URL, e.g. ``"https://dev.azure.com/Org"``.
    """
    components = urlparse(url)
    normalized = components.scheme.lower() + "://" + components.netloc.lower()
    path = components.path.lower()
    if path and "visualstudio.com" not in url.lower():
        normalized += "/" + path.split("/")[1]
    return normalized


def organization_url(repo: AzureRepo) -> str:
    """Return the organization (Services) or collection (Server) URL of *repo*."""
    base = repo.base_url.rstrip("/") if repo.base_url else _SERVICES_ORIGIN
    return f"{base}/{quote(repo.org, safe='')}"


def _stored_pat(service: str) -> AzureToken | None:
    """Return the PAT stored under *service*, or ``None`` when keyring or the entry is missing."""
    try:
        import keyring

        value = keyring.get_password(service, _USERNAME)
    except Exception as exc:  # noqa: BLE001 - any backend failure means no credential
        # The type only: a backend message could quote what it read.
        _logger.debug("azure_devops: credential store unavailable (%s)", type(exc).__name__)
        return None
    value = value.strip() if isinstance(value, str) else ""
    if not value:
        return None
    from omnigent.runner.azure_devops_client import AzureToken

    return AzureToken(value, "pat")


def _listed_by_this_host(authority: str) -> bool:
    """Whether this machine's own host list names the Server at *authority*."""
    from omnigent.git_providers import EnvInstances
    from omnigent.git_providers.azure_devops_server import listed_by_this_host

    return listed_by_this_host(authority, EnvInstances())


def _default_allowed(repo: AzureRepo | None) -> bool:
    """Whether the default PAT may go to *repo*'s host."""
    if repo is None or not repo.base_url:
        return True
    return _listed_by_this_host(urlsplit(repo.base_url).netloc)


@functools.cache
def _warn_server_pat_deprecated() -> None:
    """Log once that ``OMNIGENT_AZURE_DEVOPS_SERVER_PAT`` is deprecated."""
    _logger.warning(
        "%s is deprecated and will be removed in 0.27.0; run "
        "'az devops login --organization <url>' on this host instead",
        _SERVER_PAT_ENV,
    )


def resolve_server_token(authority: str) -> AzureToken | None:
    """Return the personal access token for the Azure DevOps Server at *authority*, or ``None``.

    Entra tokens never apply to Server. ``AZURE_DEVOPS_EXT_PAT`` (also the Services PAT)
    goes only to a Server this machine lists in its own
    ``OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS``, never to one only the Omnigent server named.
    The deprecated ``OMNIGENT_AZURE_DEVOPS_SERVER_PAT`` is the last fallback, for any
    configured Server host.

    :param authority: The Server's ``host[:port]``, e.g. ``"tfs.example.com"``.
    """
    from omnigent.runner.azure_devops_client import AzureToken, _token_from_env

    token = _token_from_env() if _listed_by_this_host(authority) else None
    if token is not None:
        return token
    # @deprecated, remove in 0.27.0: ``az devops login`` replaces the Server-only PAT.
    server_pat = os.environ.get(_SERVER_PAT_ENV, "").strip()
    if not server_pat:
        return None
    _warn_server_pat_deprecated()
    return AzureToken(server_pat, "pat")


def cli_login_token(repo: AzureRepo | None) -> AzureToken | None:
    """Return the PAT ``az devops login`` stored for *repo*, or ``None``.

    The PAT stored for *repo*'s organization wins; the default PAT is used only where
    :func:`_default_allowed` permits. With no repository, only the default PAT applies,
    and only to Azure DevOps Services.
    """
    if repo is not None:
        token = _stored_pat(_SERVICE_PREFIX + normalize_url_for_key(organization_url(repo)))
        if token is not None:
            return token
    return _stored_pat(_DEFAULT_SERVICE) if _default_allowed(repo) else None


def wrap_token(original: TokenResolver) -> TokenResolver:
    """Wrap the provider's ``_token`` so the ``az devops login`` PAT comes first."""

    @functools.wraps(original)
    def _token(repo: AzureRepo | None = None) -> AzureToken | None:
        from omnigent.git_providers.azure_devops_server import server_support_enabled

        if server_support_enabled():
            token = cli_login_token(repo)
            if token is not None:
                return token
        if repo is not None and repo.base_url:
            return resolve_server_token(urlsplit(repo.base_url).netloc)
        return original(repo)

    return _token
