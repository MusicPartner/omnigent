"""Which connected hosts apply a central setting, as counts, exceptions and pages.

The admin page shows one summary per setting: counts for every host, the few hosts that cannot
apply it, and a page of the full list on request. Hosts come from the live host registry, so
only connected hosts are listed, and each one is ``applies`` or ``unsupported``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from omnigent._fork.central_settings import registry
from omnigent._fork.central_settings.registry import CentralSetting

APPLIES = "applies"
UNSUPPORTED = "unsupported"
FILTER_ALL = "all"
FILTER_STATUSES = (FILTER_ALL, APPLIES, UNSUPPORTED)
EXCEPTION_PREVIEW_LIMIT = 5
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100

# Central settings reached hosts in this release; an older host cannot apply any of them.
MINIMUM_HOST_VERSION = "0.25"
# What a host of that release advertises; a setting with another capability came later.
_FIRST_CAPABILITIES = (
    registry.CAP_CENTRAL_SETTINGS,
    "azure_devops_server_config",
    "acp_policy_all_tools_setting",
)


def older_host_reason(version: str, capability: str = registry.CAP_CENTRAL_SETTINGS) -> str:
    """Why a host without *capability* cannot apply a setting, naming what it runs and needs."""
    runs = f"Runs Omnigent {version}" if version else "Runs an older Omnigent"
    if capability not in _FIRST_CAPABILITIES:
        return f"{runs}; needs a newer Omnigent client"
    return f"{runs}; needs {MINIMUM_HOST_VERSION} or newer"


@dataclass(frozen=True)
class HostStatus:
    """One connected host and whether it applies a setting.

    :ivar host_id: The host's identifier.
    :ivar name: The host's name as it announced itself; may be empty.
    :ivar status: ``applies`` or ``unsupported``.
    :ivar reason: Why the host cannot apply the setting; ``None`` when it applies.
    """

    host_id: str
    name: str
    status: str
    reason: str | None

    @property
    def display_name(self) -> str:
        """The name shown to an admin, falling back to the identifier."""
        return self.name or self.host_id

    def to_wire(self) -> dict[str, str | None]:
        """The row the admin page receives."""
        return {
            "host_id": self.host_id,
            "name": self.name,
            "status": self.status,
            "reason": self.reason,
        }


def host_status(
    setting: CentralSetting,
    host_id: str,
    name: str,
    capabilities: Iterable[str],
    version: str = "",
) -> HostStatus:
    """Whether a host that advertised *capabilities* applies *setting*, and why not.

    A host without a capability it needs runs an older Omnigent; *version* is what the host
    reported, or empty when unknown.
    """
    caps = list(capabilities)
    host_delivery_missing = setting.host_delivered and registry.CAP_CENTRAL_SETTINGS not in caps
    if host_delivery_missing or setting.capability not in caps:
        return HostStatus(
            host_id, name, UNSUPPORTED, older_host_reason(version, setting.capability)
        )
    return HostStatus(host_id, name, APPLIES, None)


def _sort_key(row: HostStatus) -> tuple[str, str]:
    return (row.display_name.casefold(), row.host_id)


def live_host_statuses(setting: CentralSetting, host_registry: Any) -> list[HostStatus]:
    """Every connected host's status for *setting*, sorted by display name then identifier."""
    rows: list[HostStatus] = []
    for host_id in host_registry.online_host_ids():
        conn = host_registry.get(host_id)
        if conn is None:
            continue
        hello = conn.hello
        rows.append(
            host_status(
                setting, host_id, hello.name or "", hello.capabilities, hello.version or ""
            )
        )
    return sorted(rows, key=_sort_key)


def summarize_hosts(
    statuses: list[HostStatus], preview_limit: int = EXCEPTION_PREVIEW_LIMIT
) -> dict[str, Any]:
    """Counts for every host, and the first *preview_limit* hosts that cannot apply the setting.

    The response size stays bounded however many hosts are connected: the exceptions are capped
    and ``exceptions_total`` tells the page how many more there are.
    """
    exceptions = [row for row in statuses if row.status != APPLIES]
    return {
        "total": len(statuses),
        "applies": len(statuses) - len(exceptions),
        "unsupported": len(exceptions),
        "exceptions": [row.to_wire() for row in exceptions[:preview_limit]],
        "exceptions_total": len(exceptions),
    }


def page_hosts(
    statuses: list[HostStatus], *, status: str, query: str, offset: int, limit: int
) -> tuple[list[HostStatus], int]:
    """One page of the hosts matching *status* and *query*, and how many hosts match in all.

    *status* is ``all``, ``applies`` or ``unsupported``. *query* matches the display name, case
    insensitively; an empty query matches every name. Hosts that cannot apply come first, each
    group in name order.

    :raises ValueError: *status* is not one of :data:`FILTER_STATUSES`.
    """
    if status not in FILTER_STATUSES:
        raise ValueError(f"status must be one of {list(FILTER_STATUSES)!r}")
    needle = query.strip().casefold()
    matching = [
        row
        for row in statuses
        if (status == FILTER_ALL or row.status == status) and needle in row.display_name.casefold()
    ]
    # Hosts that cannot apply come first so a failure never sits on a later page.
    matching.sort(key=lambda row: row.status == APPLIES)
    return matching[offset : offset + limit], len(matching)
