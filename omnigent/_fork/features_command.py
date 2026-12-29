"""The ``omni features`` command, and the names of release flags the fork removed."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

# Still named in the settings of servers and hosts, which must start all the same.
RETIRED_FLAGS = frozenset(
    {
        "acp_policy_all_tools",
        "azure_devops_server",
        "connection_attribution_headers",
        "credentials_fail_closed",
        "outbound_privacy",
        "project_connections",
        "request_secret",
        "unattended_sessions",
    }
)


def _features_command(original: Any, module: Any) -> Any:
    from omnigent import features_cli

    return features_cli.register_command(module.cli)


register(
    Patch(
        "omnigent.cli",
        "features_command",
        _features_command,
        None,
        "register `omni features` on the root command group",
        create=True,
    )
)
register(
    Patch(
        "omnigent.server.feature_flags",
        "_RETIRED_FEATURES",
        lambda original, _module: original | RETIRED_FLAGS,
        None,
        "a flag the fork removed is ignored with upstream's warning",
    )
)
