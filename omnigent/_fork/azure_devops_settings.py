"""Azure DevOps Server host configuration delivered to hosts and runners."""

from __future__ import annotations

import json
from typing import Any

from omnigent._fork.central_settings.registry import (
    APPLIES_NEW_SESSIONS,
    MODES,
    CentralSetting,
    register,
)
from omnigent.server.feature_flags import Feature

# Host capability: the host stamps the server's hosts into the runners it launches.
CAP_AZURE_DEVOPS_SERVER = "azure_devops_server_config"


class _ServerHosts(CentralSetting):
    def normalize(self, value: object) -> tuple[str, ...]:
        from omnigent.git_providers.azure_devops_server_config import split_entries

        if not isinstance(value, (list, tuple, str)):
            raise ValueError(f"{self.name} must be a list of host entries, not {value!r}")
        return split_entries(value)

    def to_wire(self, value: Any) -> dict[str, object]:
        return {"enabled": True, "hosts": list(value)}

    def from_wire(self, raw: object) -> tuple[str, ...] | None:
        from omnigent.git_providers.azure_devops_server_config import split_entries

        if not isinstance(raw, dict) or raw.get("enabled") is not True:
            return None
        return split_entries(raw.get("hosts"))

    def env_text(self, value: Any) -> str:
        return json.dumps(self.to_wire(value))

    def from_env(self, text: str) -> tuple[str, ...] | None:
        try:
            return self.from_wire(json.loads(text))
        except ValueError:
            return None


def _resolve_union(central: Any, local: Any) -> Any:
    """The enforced host list joins the host's own list."""
    return tuple(dict.fromkeys((*local, *central))) if central is not None else local


register(
    _ServerHosts(
        name="azure_devops_server",
        title="Azure DevOps Server hosts",
        description=(
            "On-premises Azure DevOps Server hosts that every runner recognizes, added to each "
            "host's own list."
        ),
        feature=Feature.AZURE_DEVOPS_SERVER,
        value_type="string_list",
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
