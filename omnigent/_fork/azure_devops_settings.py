"""Azure DevOps Server host configuration delivered to hosts and runners."""

from __future__ import annotations

from typing import Any

from omnigent._fork.central_settings.registry import (
    APPLIES_NEW_SESSIONS,
    MODES,
    CentralSetting,
    register,
)
from omnigent._fork.central_settings.value_types import StringList
from omnigent._fork.server_app import ForkServer, ServerPart, register_server_part

# Host capability: the host stamps the server's hosts into the runners it launches.
CAP_AZURE_DEVOPS_SERVER = "azure_devops_server_config"


class _ServerHosts(StringList):
    """Host entries, lower-cased, sent in the object form the runner's stamp has."""

    def normalize(self, value: object) -> tuple[str, ...]:
        from omnigent.git_providers.azure_devops_server_config import split_entries

        if not isinstance(value, (list, tuple, str)):
            raise ValueError(f"must be a list of host entries, not {value!r}")
        return split_entries(value)

    def to_wire(self, value: Any) -> dict[str, object]:
        return {"enabled": True, "hosts": list(value)}

    def from_wire(self, raw: object) -> tuple[str, ...] | None:
        from omnigent.git_providers.azure_devops_server_config import split_entries

        if not isinstance(raw, dict) or raw.get("enabled") is not True:
            return None
        return split_entries(raw.get("hosts"))


def _resolve_union(central: Any, local: Any) -> Any:
    """The enforced host list joins the host's own list."""
    return tuple(dict.fromkeys((*local, *central))) if central is not None else local


register(
    CentralSetting(
        name="azure_devops_server",
        title="Azure DevOps Server hosts",
        description=(
            "Your organization's own Azure DevOps Server addresses. They are added to each "
            "host's own list."
        ),
        value_type=_ServerHosts(),
        modes=MODES,
        default_value=(),
        allowed_values=None,
        stricter_locally=False,
        applies=APPLIES_NEW_SESSIONS,
        capability=CAP_AZURE_DEVOPS_SERVER,
        host_delivered=True,
        env_var="OMNIGENT_SERVER_AZURE_DEVOPS_SERVER",
        pin_config=("azure_devops", "server_hosts"),
        pin_env_var="OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS",
        resolve=_resolve_union,
        order=30,
    )
)


def _add_frontend_features(server: ForkServer, features: dict[str, bool]) -> None:
    from omnigent.git_providers.azure_devops_server import parse_server_entry

    # The web offers the Azure DevOps trigger only while this server names a Server host.
    hosts = server.central_settings.enforced_value("azure_devops_server", cached=True) or ()
    features["azure_devops_server"] = any(parse_server_entry(host) for host in hosts)


register_server_part(
    ServerPart("azure devops server", 35, add_frontend_features=_add_frontend_features)
)
