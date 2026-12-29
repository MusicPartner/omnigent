"""Host status for a central setting: the per-host rule, counts, capped exceptions and pages."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork.azure_devops_settings import CAP_AZURE_DEVOPS_SERVER
from omnigent._fork.central_settings import registry
from omnigent._fork.central_settings.host_status import (
    APPLIES,
    EXCEPTION_PREVIEW_LIMIT,
    MINIMUM_HOST_VERSION,
    UNSUPPORTED,
    HostStatus,
    host_status,
    live_host_statuses,
    older_host_reason,
    page_hosts,
    summarize_hosts,
)

_HOST_DELIVERED = registry.setting_named("azure_devops_server")
_LOCAL_ONLY = registry.setting_named("acp_policy_all_tools")
_LATER = registry.setting_named("claude_client_label")
assert _HOST_DELIVERED is not None and _HOST_DELIVERED.host_delivered
assert _LOCAL_ONLY is not None and not _LOCAL_ONLY.host_delivered
assert _LATER is not None


def _row(host_id: str, name: str, status: str = APPLIES) -> HostStatus:
    reason = None if status == APPLIES else older_host_reason("0.24")
    return HostStatus(host_id, name, status, reason)


@dataclass
class _Connection:
    name: str | None
    capabilities: list[str]
    version: str = ""
    hello: Any = field(init=False)

    def __post_init__(self) -> None:
        self.hello = SimpleNamespace(
            name=self.name, capabilities=self.capabilities, version=self.version
        )


class _Hosts:
    def __init__(self, connections: dict[str, _Connection | None]) -> None:
        self._connections = connections

    def online_host_ids(self, workspace_id: int | None = None) -> list[str]:
        return list(self._connections)

    def get(self, host_id: str, workspace_id: int | None = None) -> _Connection | None:
        return self._connections[host_id]


class TestHostStatus:
    def test_a_host_with_the_setting_applies(self) -> None:
        caps = [CAP_AZURE_DEVOPS_SERVER, registry.CAP_CENTRAL_SETTINGS]
        row = host_status(_HOST_DELIVERED, "h1", "Alpha", caps)
        assert row == HostStatus("h1", "Alpha", APPLIES, None)

    def test_a_host_delivered_setting_needs_the_central_capability_too(self) -> None:
        row = host_status(
            _HOST_DELIVERED,
            "h1",
            "Alpha",
            [CAP_AZURE_DEVOPS_SERVER, registry.CAP_CENTRAL_SETTINGS],
        )
        assert row.status == APPLIES
        older = host_status(_HOST_DELIVERED, "h2", "Beta", [CAP_AZURE_DEVOPS_SERVER])
        assert older == HostStatus("h2", "Beta", UNSUPPORTED, older_host_reason(""))

    def test_a_host_without_the_setting_capability_names_the_version_it_needs(self) -> None:
        row = host_status(_LOCAL_ONLY, "h1", "Alpha", [], "0.24.1")
        assert row == HostStatus(
            "h1",
            "Alpha",
            UNSUPPORTED,
            f"Runs Omnigent 0.24.1; needs {MINIMUM_HOST_VERSION} or newer",
        )
        assert MINIMUM_HOST_VERSION == "0.25"

    def test_an_unreported_version_says_an_older_omnigent(self) -> None:
        assert older_host_reason("") == "Runs an older Omnigent; needs 0.25 or newer"

    def test_a_setting_from_a_later_release_asks_for_a_newer_client(self) -> None:
        first = [
            setting.capability
            for setting in registry.settings()
            if setting.capability != _LATER.capability
        ]
        row = host_status(_LATER, "h1", "Alpha", first, "0.25.0")
        assert row.status == UNSUPPORTED
        assert row.reason == "Runs Omnigent 0.25.0; needs a newer Omnigent client"
        for capability in first:
            assert older_host_reason("0.24.0", capability).endswith("needs 0.25 or newer")
        row = host_status(_LATER, "h1", "Alpha", [_LATER.capability], "0.26.0")
        assert row.status == APPLIES

    def test_a_local_only_setting_applies_with_its_capability_alone(self) -> None:
        row = host_status(_LOCAL_ONLY, "h1", "Alpha", [_LOCAL_ONLY.capability])
        assert row.status == APPLIES

    def test_display_name_falls_back_to_the_identifier(self) -> None:
        assert _row("host-7", "").display_name == "host-7"
        assert _row("host-7", "Build").display_name == "Build"


class TestLiveHostStatuses:
    def test_sorts_by_display_name_then_identifier_and_skips_vanished_hosts(self) -> None:
        hosts = _Hosts(
            {
                "h3": _Connection("beta", [_LOCAL_ONLY.capability]),
                "h1": _Connection("Alpha", [_LOCAL_ONLY.capability]),
                "gone": None,
                "h2": _Connection("", []),
            }
        )
        rows = live_host_statuses(_LOCAL_ONLY, hosts)
        assert [row.host_id for row in rows] == ["h1", "h3", "h2"]
        assert [row.status for row in rows] == [APPLIES, APPLIES, UNSUPPORTED]

    def test_no_connected_hosts_gives_no_rows(self) -> None:
        assert live_host_statuses(_LOCAL_ONLY, _Hosts({})) == []


class TestSummarizeHosts:
    def test_no_hosts_counts_zero(self) -> None:
        assert summarize_hosts([]) == {
            "total": 0,
            "applies": 0,
            "unsupported": 0,
            "exceptions": [],
            "exceptions_total": 0,
        }

    def test_every_host_applying_has_no_exceptions(self) -> None:
        summary = summarize_hosts([_row("a", "A"), _row("b", "B")])
        assert (summary["total"], summary["applies"], summary["unsupported"]) == (2, 2, 0)
        assert summary["exceptions"] == []
        assert summary["exceptions_total"] == 0

    def test_exceptions_are_capped_and_the_total_is_kept(self) -> None:
        statuses = [_row(f"h{i}", f"Host {i:02d}", UNSUPPORTED) for i in range(12)]
        statuses.append(_row("ok", "Ok", APPLIES))
        summary = summarize_hosts(statuses)
        assert (summary["total"], summary["applies"], summary["unsupported"]) == (13, 1, 12)
        assert len(summary["exceptions"]) == EXCEPTION_PREVIEW_LIMIT
        assert summary["exceptions_total"] == 12
        assert summary["exceptions"][0] == {
            "host_id": "h0",
            "name": "Host 00",
            "status": UNSUPPORTED,
            "reason": older_host_reason("0.24"),
        }

    def test_the_preview_limit_is_a_parameter(self) -> None:
        statuses = [_row("a", "A", UNSUPPORTED), _row("b", "B", UNSUPPORTED)]
        assert len(summarize_hosts(statuses, preview_limit=1)["exceptions"]) == 1


class TestPageHosts:
    _ROWS = [
        _row("h1", "Alpha"),
        _row("h2", "Beta", UNSUPPORTED),
        _row("h3", "Gamma"),
        _row("h4", "Delta", UNSUPPORTED),
    ]

    def test_pages_the_matching_hosts_and_reports_the_match_count(self) -> None:
        page, total = page_hosts(self._ROWS, status="all", query="", offset=1, limit=2)
        assert total == 4
        assert [row.host_id for row in page] == ["h4", "h1"]

    def test_hosts_that_cannot_apply_come_first_in_the_all_view(self) -> None:
        page, _ = page_hosts(self._ROWS, status="all", query="", offset=0, limit=2)
        assert [row.host_id for row in page] == ["h2", "h4"]

    def test_a_status_filter_counts_only_matching_hosts(self) -> None:
        page, total = page_hosts(self._ROWS, status=UNSUPPORTED, query="", offset=0, limit=10)
        assert total == 2
        assert [row.host_id for row in page] == ["h2", "h4"]

    def test_a_name_filter_is_case_insensitive_and_trims_spaces(self) -> None:
        page, total = page_hosts(self._ROWS, status="all", query="  AMM ", offset=0, limit=10)
        assert (total, [row.host_id for row in page]) == (1, ["h3"])

    def test_the_name_filter_matches_the_identifier_when_there_is_no_name(self) -> None:
        rows = [_row("host-9", "")]
        page, total = page_hosts(rows, status="all", query="host-9", offset=0, limit=10)
        assert (total, [row.host_id for row in page]) == (1, ["host-9"])

    def test_an_offset_past_the_end_gives_an_empty_page_with_the_total(self) -> None:
        page, total = page_hosts(self._ROWS, status="all", query="", offset=10, limit=5)
        assert (page, total) == ([], 4)

    def test_an_unknown_status_is_refused(self) -> None:
        with pytest.raises(ValueError, match="status must be one of"):
            page_hosts(self._ROWS, status="offline", query="", offset=0, limit=10)
