"""Tests for the per-host harness version report and the update decision."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from omnigent._fork.harness_version_sources import NPM_REGISTRY, LatestVersionSource
from omnigent.harness_install_spec import HarnessInstallSpec
from omnigent.harness_versions import LatestVersionClient
from omnigent.onboarding import harness_report, harness_update
from omnigent.onboarding.harness_install import HarnessInstallResult


class _LatestFake:
    """Answers latest-version lookups with canned versions keyed by package name."""

    def __init__(self, versions: dict[str, str]) -> None:
        self._versions = versions
        self.sources: list[LatestVersionSource] = []

    def __call__(self, source: LatestVersionSource, timeout_s: float) -> str:
        self.sources.append(source)
        if source.name in self._versions:
            return self._versions[source.name]
        raise OSError("no canned version for this package")


def _client(versions: dict[str, str] | None = None) -> LatestVersionClient:
    return LatestVersionClient(fetch_version=_LatestFake(versions or {}))


@dataclass
class _Host:
    """Installed versions per install key; ``None`` means the binary is absent."""

    versions: dict[str, str | None] = field(default_factory=dict)

    def probe(self, key: str) -> tuple[bool, str | None]:
        version = self.versions.get(key)
        return version is not None, version


def _specs() -> dict[str, HarnessInstallSpec]:
    """Claude and Codex are in the update table; Cursor and the plugin are not."""
    return {
        "anthropic": HarnessInstallSpec("Claude", "claude", None, min_version="2.1.161"),
        "openai": HarnessInstallSpec("Codex", "codex", "@openai/codex"),
        "example": HarnessInstallSpec("Example", "example", "example-cli"),
        "cursor": HarnessInstallSpec("Cursor", "cursor-agent", None),
    }


@pytest.fixture
def two_harness_host(monkeypatch: pytest.MonkeyPatch) -> _Host:
    """A host with Claude too old, Codex behind, and Cursor missing."""
    host = _Host({"anthropic": "2.1.160", "openai": "0.160.0", "cursor": None, "example": "1.0.0"})
    monkeypatch.setattr(harness_report, "_all_harness_install", _specs)
    monkeypatch.setattr(harness_report, "read_acp_agents", dict)
    monkeypatch.setattr(harness_report, "harness_cli_version_probe", host.probe)
    return host


def _rows_by_harness(client: LatestVersionClient, *, check_latest: bool = True) -> dict:
    return {
        row.harness: row
        for row in harness_report.build_harness_report(client, check_latest=check_latest)
    }


def test_report_classifies_each_harness_and_offers_updates_only_where_allowed(
    two_harness_host: _Host,
) -> None:
    rows = _rows_by_harness(_client({"@openai/codex": "0.170.0"}))

    claude = rows["claude"]
    assert claude.status == "too-old"
    assert claude.can_update is True
    assert claude.minimum_version == "2.1.161"

    codex = rows["codex"]
    assert codex.status == "update-available"
    assert codex.latest_version == "0.170.0"
    assert codex.latest_source == NPM_REGISTRY
    assert codex.can_update is True

    cursor = rows["cursor"]
    assert cursor.status == "missing"
    assert cursor.can_update is False


def test_report_never_offers_update_for_a_cli_outside_the_update_table(
    two_harness_host: _Host,
) -> None:
    rows = _rows_by_harness(_client({"example-cli": "1.1.0"}))
    assert rows["example"].status == "update-available"
    assert rows["example"].can_update is False


def test_report_does_no_registry_traffic_unless_the_latest_check_is_requested(
    two_harness_host: _Host,
) -> None:
    fake = _LatestFake({"@openai/codex": "0.170.0"})
    client = LatestVersionClient(fetch_version=fake)

    rows = _rows_by_harness(client, check_latest=False)

    assert fake.sources == []
    assert rows["codex"].latest_version is None
    assert rows["codex"].latest_error is None
    # The source is still declared, so the UI can say the version was not checked.
    assert rows["codex"].latest_source == NPM_REGISTRY
    assert rows["codex"].status == "ok"


def test_report_rows_are_sorted_by_display_name(two_harness_host: _Host) -> None:
    rows = harness_report.build_harness_report(_client())
    names = [row.display.casefold() for row in rows]
    assert names == sorted(names)


def test_report_keeps_installed_version_when_the_registry_is_unreachable(
    two_harness_host: _Host,
) -> None:
    rows = _rows_by_harness(_client())
    codex = rows["codex"]
    assert codex.status == "ok"
    assert codex.latest_version is None
    assert codex.latest_error == "OSError"


def test_default_report_returns_cached_latest_versions_without_any_lookup(
    two_harness_host: _Host,
) -> None:
    fake = _LatestFake({"@openai/codex": "0.170.0"})
    client = LatestVersionClient(fetch_version=fake)
    harness_report.build_harness_report(client, check_latest=True)
    lookups_after_check = len(fake.sources)

    rows = _rows_by_harness(client, check_latest=False)

    assert len(fake.sources) == lookups_after_check
    codex = rows["codex"]
    assert codex.latest_version == "0.170.0"
    assert codex.status == "update-available"
    assert codex.latest_checked_at is not None
    assert codex.latest_checked_at.endswith("+00:00")
    # A harness with no latest source has no check time to show.
    assert rows["claude"].latest_checked_at is None


class _InstallerFake:
    """Stands in for try_install_harness_cli; moves the host's version on success."""

    def __init__(self, host: _Host, key: str, result: HarnessInstallResult, after: str) -> None:
        self._host = host
        self._key = key
        self._result = result
        self._after = after
        self.updates: list[str] = []

    def __call__(self, key: str, *, update: bool) -> HarnessInstallResult:
        assert update, "without it Windows skips the installer of a working CLI"
        self.updates.append(key)
        self._host.versions[self._key] = self._after
        return self._result


@pytest.fixture
def codex_host(monkeypatch: pytest.MonkeyPatch) -> _Host:
    """A host with Codex installed at 0.160.0, which is update-eligible."""
    host = _Host({"openai": "0.160.0", "qwen": "1.0.0"})
    specs = {
        "openai": HarnessInstallSpec("Codex", "codex", "@openai/codex", min_version="0.137.0"),
        "qwen": HarnessInstallSpec("Qwen Code", "qwen", "qwen-cli"),
        "cursor": HarnessInstallSpec("Cursor", "cursor-agent", None),
    }
    monkeypatch.setattr(harness_update, "_all_harness_install", lambda: specs)
    monkeypatch.setattr(harness_update, "harness_install_spec", specs.get)
    monkeypatch.setattr(harness_update, "harness_cli_version_probe", host.probe)
    return host


def _use_installer(
    monkeypatch: pytest.MonkeyPatch,
    host: _Host,
    key: str,
    result: HarnessInstallResult,
    after: str,
) -> _InstallerFake:
    fake = _InstallerFake(host, key, result, after)
    monkeypatch.setattr(harness_update, "try_install_harness_cli", fake)
    return fake


LATEST_CODEX = _client({"@openai/codex": "0.170.0"})


def test_update_refuses_while_sessions_run_unless_forced(
    codex_host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _use_installer(
        monkeypatch, codex_host, "openai", HarnessInstallResult(True, None), "0.170.0"
    )
    busy = harness_update.update_harness_cli(
        "codex", force=False, running_sessions=2, client=LATEST_CODEX
    )
    assert busy.status == "busy"
    assert busy.running_sessions == 2
    assert fake.updates == []

    forced = harness_update.update_harness_cli(
        "codex", force=True, running_sessions=2, client=LATEST_CODEX
    )
    assert forced.status == "ok"
    assert forced.version_after == "0.170.0"


def test_update_reports_the_version_before_and_after(
    codex_host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _use_installer(
        monkeypatch, codex_host, "openai", HarnessInstallResult(True, None), "0.170.0"
    )
    outcome = harness_update.update_harness_cli(
        "codex", force=False, running_sessions=0, client=LATEST_CODEX
    )
    assert outcome.status == "ok"
    assert (outcome.version_before, outcome.version_after) == ("0.160.0", "0.170.0")
    assert fake.updates == ["openai"]


@pytest.mark.parametrize(
    ("result", "error"),
    [
        (HarnessInstallResult(False, "npm is not available"), "npm is not available"),
        # The old CLI works, so upstream's installer reports success.
        (
            HarnessInstallResult(True, None),
            "the update ran, but 'codex' did not move past 0.160.0",
        ),
        (HarnessInstallResult(True, "no permission"), "no permission"),
    ],
)
def test_update_fails_when_the_old_version_remains(
    codex_host: _Host, monkeypatch: pytest.MonkeyPatch, result: HarnessInstallResult, error: str
) -> None:
    _use_installer(monkeypatch, codex_host, "openai", result, "0.160.0")
    outcome = harness_update.update_harness_cli(
        "codex", force=False, running_sessions=0, client=LATEST_CODEX
    )
    assert outcome.status == "failed"
    assert outcome.version_after == "0.160.0"
    assert outcome.error == error


def test_update_is_a_noop_when_already_current(
    codex_host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _use_installer(
        monkeypatch, codex_host, "openai", HarnessInstallResult(True, None), "0.170.0"
    )
    codex_host.versions["openai"] = "0.170.0"
    outcome = harness_update.update_harness_cli(
        "codex", force=False, running_sessions=0, client=LATEST_CODEX
    )
    assert outcome.status == "noop"
    assert fake.updates == []


def test_update_is_unsupported_for_a_harness_outside_the_update_table(
    codex_host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _use_installer(
        monkeypatch, codex_host, "cursor", HarnessInstallResult(True, None), "1.0.0"
    )
    outcome = harness_update.update_harness_cli(
        "cursor", force=False, running_sessions=0, client=LATEST_CODEX
    )
    assert outcome.status == "unsupported"
    assert "cannot be updated from the UI" in (outcome.error or "")
    assert fake.updates == []


def test_update_looks_up_the_package_of_the_harness_it_updates(
    codex_host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _use_installer(
        monkeypatch, codex_host, "qwen", HarnessInstallResult(True, None), "1.1.0"
    )
    outcome = harness_update.update_harness_cli(
        "qwen", force=False, running_sessions=0, client=_client({"qwen-cli": "1.1.0"})
    )
    assert outcome.status == "ok"
    assert outcome.version_after == "1.1.0"
    assert fake.updates == ["qwen"]


def test_update_makes_no_lookup_when_update_checks_are_disabled(
    codex_host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIGENT_NO_UPDATE_CHECK", "1")
    fake = _use_installer(
        monkeypatch, codex_host, "openai", HarnessInstallResult(True, None), "0.170.0"
    )
    latest = _LatestFake({"@openai/codex": "0.170.0"})
    outcome = harness_update.update_harness_cli(
        "codex",
        force=False,
        running_sessions=0,
        client=LatestVersionClient(fetch_version=latest),
    )
    # Installed 0.160.0 is above the 0.137.0 floor and no latest is known, so nothing runs.
    assert outcome.status == "noop"
    assert latest.sources == []
    assert fake.updates == []
