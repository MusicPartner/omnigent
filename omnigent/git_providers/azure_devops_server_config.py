"""The Azure DevOps Server host list a process applies, and its stamp shape.

The list is the ``azure_devops_server`` central setting. An operator enforces it in the admin
settings, or pins it in the server config (``azure_devops.server_hosts``) or the server
environment (``OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS``). The server sends an enforced list
to each host at runner launch and to the host process itself; the host stamps it into the
runner's environment (``OMNIGENT_SERVER_AZURE_DEVOPS_SERVER``). Standard library only.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from omnigent._fork.central_settings import registry, state

HOSTS_ENV_VAR = "OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS"
STAMP_ENV_VAR = "OMNIGENT_SERVER_AZURE_DEVOPS_SERVER"
CONFIG_SECTION = "azure_devops"
CONFIG_HOSTS_KEY = "server_hosts"
# Host capability: the host stamps the server's hosts into the runners it launches.
CAP_SERVER_CONFIG = registry.CAP_AZURE_DEVOPS_SERVER


@dataclass(frozen=True)
class ServerStamp:
    """The enforced Azure DevOps Server settings as a process sees them.

    :ivar enabled: Whether the list applies; the server sends a list only when it applies.
    :ivar entries: Host entries, ``host[:port][/prefix][@api-version]``.
    """

    enabled: bool
    entries: tuple[str, ...]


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


def server_stamp(environ: Mapping[str, str] | None = None) -> ServerStamp | None:
    """The enforced host list this process applies, or ``None`` when hosts decide.

    On the server this is the enforced value; on a runner, the stamp in its environment; on a
    host, the list the server pushed to it.
    """
    entries = state.central_value("azure_devops_server", environ)
    if not entries:
        return None
    return ServerStamp(True, tuple(entries))
