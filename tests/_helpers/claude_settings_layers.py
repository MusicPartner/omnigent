"""What Claude Code ends up with from its process environment and its settings files.

Claude Code puts the ``env`` of the person's settings, the project's and ``--settings`` over
its process environment, in this order; the last ``apiKeyHelper`` runs. A host-managed CLI
takes the names below from its process environment only, whatever a settings file says.
Measured with Claude Code 2.1.337 and 2.1.358.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from omnigent.project_connections import ambient_credentials_to_strip
from omnigent.runner.managed_connection_delivery import NETWORK_REDIRECT_ENV

SWITCH = "CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST"
CREDENTIALS = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")
_PROCESS_ONLY = {
    SWITCH,
    *ambient_credentials_to_strip("claude"),
    *(name.upper() for name in NETWORK_REDIRECT_ENV),
    "CLAUDE_CODE_CERT_STORE",
    "CLAUDE_CODE_CLIENT_KEY_PASSPHRASE",
    "CLAUDE_CODE_SUBAGENT_MODEL",
    "NODE_TLS_REJECT_UNAUTHORIZED",
}


def settings_of(owner: str, **env: str) -> dict[str, Any]:
    """Settings of *owner* that name every credential, an address and a key helper."""
    return {
        "apiKeyHelper": f"echo {owner}",
        "env": {
            **dict.fromkeys(CREDENTIALS, owner),
            "ANTHROPIC_BASE_URL": f"https://{owner}.example.com",
            "ANTHROPIC_CUSTOM_HEADERS": f"x-owner: {owner}",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            SWITCH: "0",
            "UNRELATED": owner,
            **env,
        },
    }


def claude_uses(
    environ: Mapping[str, str | None], layers: Sequence[Mapping[str, Any]]
) -> dict[str, str]:
    """The variables the CLI runs with, and its ``apiKeyHelper``.

    :param environ: The CLI's process environment.
    :param layers: The settings it reads, the last one from ``--settings``.
    """
    used = {name: value for name, value in environ.items() if value is not None}
    managed = used.get(SWITCH) == "1"
    helper = ""
    for layer in layers:
        if not managed:
            helper = layer.get("apiKeyHelper", helper)
        used.update(
            (name, value)
            for name, value in (layer.get("env") or {}).items()
            if not (managed and name.upper() in _PROCESS_ONLY)
        )
    return {**used, "apiKeyHelper": helper}
