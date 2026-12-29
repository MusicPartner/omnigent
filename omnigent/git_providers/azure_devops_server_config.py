"""The Azure DevOps Server host list a process applies, and its stamp shape.

The list is the ``azure_devops_server`` central setting. An operator enforces it in the admin
settings, or pins it in the server config (``azure_devops.server_hosts``) or the server
environment (``OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS``). The server sends an enforced list
to each host at runner launch and to the host process itself; the host stamps it into the
runner's environment (``OMNIGENT_SERVER_AZURE_DEVOPS_SERVER``). Standard library only.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnigent._fork.central_settings import state

HOSTS_ENV_VAR = "OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS"
STAMP_ENV_VAR = "OMNIGENT_SERVER_AZURE_DEVOPS_SERVER"


def split_entries(value: object) -> tuple[str, ...]:
    """Read host entries from a list or a comma-separated string, lower-cased, deduplicated."""
    if isinstance(value, str):
        items: list[object] = list(value.split(","))
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        return ()
    cleaned = (item.strip().lower() for item in items if isinstance(item, str))
    return tuple(dict.fromkeys(entry for entry in cleaned if entry))


def server_stamp(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The enforced host entries this process applies; none when hosts decide.

    On the server this is the enforced value; on a runner, the stamp in its environment; on a
    host, the list the server pushed to it.
    """
    return tuple(state.central_value("azure_devops_server", environ) or ())
