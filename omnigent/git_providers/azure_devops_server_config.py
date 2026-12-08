"""Where Azure DevOps Server hosts are configured, and how the server hands them to runners.

The server reads the host list from ``azure_devops.server_hosts`` in its config file (a YAML
list or a comma-separated string, same entry syntax as
``OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS``). When that environment variable is set on the
server it wins and the file key is ignored.

The server sends its list and the value of its ``azure_devops_server`` release feature to
each host when it launches a runner. The host stamps them into the runner's environment
(``OMNIGENT_SERVER_AZURE_DEVOPS_SERVER``). The runner merges the stamped list with its own
environment list, and uses the stamped feature value only when its own environment does not
name the feature. Standard library only.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass

HOSTS_ENV_VAR = "OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS"
STAMP_ENV_VAR = "OMNIGENT_SERVER_AZURE_DEVOPS_SERVER"
CONFIG_SECTION = "azure_devops"
CONFIG_HOSTS_KEY = "server_hosts"
# Host capability: the host stamps the server's hosts and flag into the runners it launches.
CAP_SERVER_CONFIG = "azure_devops_server_config"


@dataclass(frozen=True)
class ServerStamp:
    """The server's Azure DevOps Server settings as a runner sees them.

    :ivar enabled: The server's ``azure_devops_server`` feature value.
    :ivar entries: Host entries, ``host[:port][/prefix][@api-version]``.
    """

    enabled: bool
    entries: tuple[str, ...]

    def payload(self) -> dict[str, object]:
        """The wire form carried on the launch frame and the runner environment."""
        return {"enabled": self.enabled, "hosts": list(self.entries)}


# Set once by the server process; runners read the stamp from their environment instead.
_server_stamp: ServerStamp | None = None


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


def effective_entries(
    config: Mapping[str, object], environ: Mapping[str, str] | None = None
) -> tuple[str, ...]:
    """The server's host entries: the environment variable when set, else the config file."""
    env = os.environ if environ is None else environ
    from_env = split_entries(env.get(HOSTS_ENV_VAR, ""))
    if from_env:
        return from_env
    section = config.get(CONFIG_SECTION)
    if not isinstance(section, Mapping):
        return ()
    return split_entries(section.get(CONFIG_HOSTS_KEY))


def configure_server(stamp: ServerStamp | None) -> None:
    """Record the server process's settings; ``None`` clears them."""
    global _server_stamp
    _server_stamp = stamp


def parse_stamp(raw: str | None) -> ServerStamp | None:
    """Decode a stamp from its JSON form; anything malformed counts as no stamp."""
    if not raw:
        return None
    try:
        decoded = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(decoded, dict) or not isinstance(decoded.get("enabled"), bool):
        return None
    return ServerStamp(decoded["enabled"], split_entries(decoded.get("hosts")))


def server_stamp(environ: Mapping[str, str] | None = None) -> ServerStamp | None:
    """The settings in effect: this process's own as the server, else the launch stamp."""
    if _server_stamp is not None:
        return _server_stamp
    env = os.environ if environ is None else environ
    return parse_stamp(env.get(STAMP_ENV_VAR))


def launch_stamp(feature_enabled: bool) -> dict[str, object] | None:
    """What the server sends a host at runner launch, or ``None`` when there is nothing to send.

    Nothing is sent while the feature is off or no host is configured, so a host's own
    environment and flag behave as before.
    """
    stamp = _server_stamp
    if stamp is None or not stamp.entries or not feature_enabled:
        return None
    return ServerStamp(True, stamp.entries).payload()


def server_launch_value() -> dict[str, object] | None:
    """What this server sends at runner launch, using the feature value it was configured with."""
    stamp = _server_stamp
    return launch_stamp(stamp.enabled) if stamp is not None else None
