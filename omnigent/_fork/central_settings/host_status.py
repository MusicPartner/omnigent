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

OLDER_CLIENT_REASON = (
    "Runs an older client that cannot apply central settings. Update it to apply this setting."
)
SETTING_UNSUPPORTED_REASON = (
    "Runs a client that does not support this setting. Update it to apply this setting."
)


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
    setting: CentralSetting, host_id: str, name: str, capabilities: Iterable[str]
) -> HostStatus:
    """Whether a host that advertised *capabilities* applies *setting*, and why not."""
    caps = list(capabilities)
    if setting.host_delivered and registry.CAP_CENTRAL_SETTINGS not in caps:
        return HostStatus(host_id, name, UNSUPPORTED, OLDER_CLIENT_REASON)
    if setting.capability not in caps:
        return HostStatus(host_id, name, UNSUPPORTED, SETTING_UNSUPPORTED_REASON)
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
        rows.append(host_status(setting, host_id, conn.hello.name or "", conn.hello.capabilities))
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
    insensitively; an empty query matches every name.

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
    return matching[offset : offset + limit], len(matching)
