"""Azure DevOps REST request boundary."""

from __future__ import annotations

from typing import Any

import httpx


def require_origin(client: Any, url: httpx.URL) -> None:
    """Check the final URL before sending the client's authorization header."""
    from omnigent.runner.azure_devops_client import _ADO_HOST, AzureDevOpsError

    # Only the fork's client patch sets ``_origin``; unpatched clients talk to the cloud host.
    origin = getattr(client, "_origin", None) or httpx.URL(f"https://{_ADO_HOST}")
    if (url.scheme, url.host, url.port) != ("https", origin.host, origin.port):
        raise AzureDevOpsError(
            0, f"Refusing to send a request outside https://{origin.netloc.decode()}"
        )
