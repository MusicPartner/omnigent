"""Per-harness installed-versus-latest report for one host.

Each row covers one CLI harness, from its install spec, or one configured ACP agent.
The host answers ``GET /v1/hosts/{id}/harnesses/report`` with these rows, and
the update action is offered only for a row :func:`build_harness_report` marks
``can_update``.
"""

from __future__ import annotations

from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import Any

from omnigent._fork.harness_version_sources import (
    UPDATABLE_INSTALL_KEYS,
    LatestVersionSource,
    latest_source,
)
from omnigent.acp_builtin_agents import builtin_acp_harness
from omnigent.harness_install_spec import HarnessInstallSpec
from omnigent.harness_versions import (
    LATEST_VERSION_MAX_WORKERS,
    STATUS_TOO_OLD,
    STATUS_UPDATE_AVAILABLE,
    LatestVersionClient,
    LatestVersionLookup,
    cached_latest_versions_by_source,
    classify_harness_version,
    default_latest_version_client,
    latest_versions_by_source,
)
from omnigent.onboarding import harness_install
from omnigent.onboarding.acp_auth import AcpAgentEntry
from omnigent.onboarding.fork_acp_readiness import (
    ACP_PREFIX,
    acp_start,
    read_acp_agents,
    starts_another_program,
)
from omnigent.onboarding.fork_harness_state import (
    configured_program,
    configured_program_state,
    is_usual_program,
    key_state,
    named_command,
    program_state,
)
from omnigent.onboarding.harness_install import (
    _UI_INSTALLABLE_HARNESS_TO_KEY,
    _all_harness_install,
)


@dataclass(frozen=True)
class HarnessReportRow:
    """One harness's installed, minimum, and latest versions with its status.

    :param harness: The identifier the update route accepts, e.g. ``"claude"``
        or ``"cursor"``.
    :param display: Human label for the UI, e.g. ``"Claude"``.
    :param installed_version: The installed version, or ``None`` when missing or
        unreadable.
    :param minimum_version: The lowest supported version, or ``None``.
    :param latest_version: The newest published version, or ``None`` when the
        source is unknown or no version could be fetched.
    :param latest_source: The registry kind that answered, e.g. ``"npm"``, or
        ``None`` when no source is declared.
    :param latest_error: The failure class from the latest-version lookup, e.g.
        ``"URLError"``; ``None`` when the lookup succeeded or was not attempted.
    :param latest_checked_at: UTC time of the registry attempt behind
        ``latest_version``, e.g. ``"2026-12-16T22:47:03+00:00"``; ``None`` when no
        lookup ran or is cached.
    :param status: One of the statuses in :mod:`omnigent.harness_versions`.
    :param can_update: Whether the update action is offered for this row.
    :param cannot_start: Why it cannot start here, in words for every screen that shows it.
    """

    harness: str
    display: str
    installed_version: str | None
    minimum_version: str | None
    latest_version: str | None
    latest_source: str | None
    latest_error: str | None
    latest_checked_at: str | None
    status: str
    can_update: bool
    cannot_start: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return the JSON-serializable row for the host reply and the REST route."""
        return asdict(self)


@dataclass(frozen=True)
class _ProbedHarness:
    """Local facts about one harness, gathered before any network lookup."""

    harness: str
    display: str
    binary_present: bool
    installed_version: str | None
    minimum_version: str | None
    latest_source: LatestVersionSource | None
    updatable: bool
    cannot_start: str | None = None


def harness_install_key_for(harness: str) -> str | None:
    """Resolve any harness identifier to its install-spec key, with no UI allowlist.

    Unlike :func:`~omnigent.onboarding.harness_install.ui_install_key`, this also
    resolves harnesses a host plugin contributes, so the update path can find their
    spec.

    :param harness: A harness identifier, e.g. ``"claude"``, ``"codex-native"``,
        or a plugin key such as ``"kimi"``.
    :returns: The install-spec key, e.g. ``"anthropic"``, or ``None`` when the
        identifier maps to no install spec.
    """
    harness = builtin_acp_harness(harness) or harness
    key = harness_install._UI_INSTALLABLE_HARNESS_TO_KEY.get(harness)
    key = key or harness_install._all_harness_name_to_key().get(harness)
    if key is None and harness in harness_install._all_harness_install():
        return harness
    return key


def harness_cli_version_probe(key: str) -> tuple[bool, str | None]:
    """Probe a harness CLI's installed version with the readiness timeout.

    Unlike :func:`~omnigent.onboarding.harness_install.harness_cli_version`, this
    reports whether the binary exists apart from whether its version could be read,
    so a hung ``--version`` shows as "installed, version unknown" rather than
    "missing".

    :param key: A harness family or install key, e.g. ``"openai"``.
    :returns: ``(binary_present, version)``; ``version`` is ``None`` when the
        probe timed out or the output did not parse.
    """
    if key == harness_install.COPILOT_KEY:  # a package, not a program
        installed = harness_install.harness_cli_installed(key)
        return installed, harness_install.harness_cli_version(key)[0] if installed else None
    spec = harness_install.harness_install_spec(key)
    if spec is None:
        return False, None
    return _program_version(spec, harness_install.harness_cli_binary(key))


def _program_version(spec: HarnessInstallSpec, binary: str | None) -> tuple[bool, str | None]:
    """Return whether *binary* exists and the version it prints within the probe timeout."""
    if binary is None:
        return False, None
    return True, harness_install._harness_cli_version_string(
        spec, binary, harness_install.READINESS_CLI_PROBE_TIMEOUT_S
    )


def _report_id_for_install_key(install_key: str) -> str:
    """Return the identifier the install and update routes accept for *install_key*.

    Prefers the UI-installable spelling (``"anthropic"`` becomes ``"claude"``) so a
    row's ``harness`` round-trips through ``ui_install_key``.
    """
    for ui_id, mapped in _UI_INSTALLABLE_HARNESS_TO_KEY.items():
        if mapped == install_key:
            return ui_id
    return install_key


def _probe_harness(key: str, spec: HarnessInstallSpec) -> _ProbedHarness:
    """Read one harness's installed version; an ACP agent's command names its program."""
    program_key = builtin_acp_harness(key)
    # The installer cannot reach a Claude Code or Codex that a variable names.
    reached = not named_command(key)
    # The Claude Code terminal starts this one, which the installer does not reach either.
    configured = (
        configured_program("claude-native") if key == harness_install.ANTHROPIC_FAMILY else None
    )
    refused = None
    if key == harness_install.OPENAI_FAMILY:
        # Codex's row stays the usual program's, unless one that the config names is refused.
        for harness in ("codex-native", "codex"):
            program = configured_program(harness)
            if program and program_state(key, program)[0] is not True:
                state = configured_program_state(harness)
                configured, refused = program, state[1] if state else None
                break
    if configured:
        reached = False
        cannot_start = refused or program_state(key, configured)[1]
        binary_present, installed = _program_version(spec, configured)
    elif not key.startswith(ACP_PREFIX):
        _, cannot_start = key_state(key)
        binary_present, installed = harness_cli_version_probe(key)
    else:
        start = acp_start(key)
        cannot_start = start.reason if start.state is False or program_key else None
        if start.program is not None and starts_another_program(start.program):
            binary_present, installed = True, None
        else:
            binary_present, installed = _program_version(spec, start.program)
        # Nor another Copilot than the usual one, which an entry's own path can name.
        reached = bool(
            program_key and start.program and is_usual_program(program_key, start.program)
        )
    return _ProbedHarness(
        harness=_report_id_for_install_key(key),
        display=spec.display,
        binary_present=binary_present,
        installed_version=installed,
        minimum_version=spec.min_version,
        latest_source=latest_source(spec),
        updatable=reached and (program_key or key) in UPDATABLE_INSTALL_KEYS,
        cannot_start=cannot_start,
    )


def _agent_spec(
    key: str, agent: AcpAgentEntry, installs: Mapping[str, HarnessInstallSpec]
) -> HarnessInstallSpec:
    """Return what an ACP agent installs: the built-in agent's program, or its own command."""
    if built_in := installs.get(builtin_acp_harness(key) or ""):
        return replace(built_in, display=agent.name)
    return HarnessInstallSpec(agent.name, agent.command, None)


def _probe_all() -> list[_ProbedHarness]:
    """Probe every harness with a bounded pool, so hung CLIs do not run back to back."""
    agents = read_acp_agents() or {}
    installs = _all_harness_install()
    specs = {
        **{key: _agent_spec(key, a, installs) for key, a in agents.items()},
        **installs,
    }
    keys = sorted(specs)
    with ThreadPoolExecutor(
        max_workers=LATEST_VERSION_MAX_WORKERS, thread_name_prefix="harness-report-probe"
    ) as executor:
        return list(executor.map(_probe_harness, keys, map(specs.__getitem__, keys)))


def _utc_iso(epoch_seconds: float) -> str:
    """Render a wall-clock epoch as an ISO 8601 UTC timestamp."""
    return datetime.fromtimestamp(epoch_seconds, tz=UTC).isoformat()


def build_harness_report(
    client: LatestVersionClient | None = None,
    *,
    check_latest: bool = False,
) -> list[HarnessReportRow]:
    """Build the report for this host's harnesses.

    Installed versions are always read locally. With *check_latest*, latest versions
    are looked up through the client. Otherwise only still-fresh cached lookups are
    used, so a default call sends no network traffic yet shows an earlier check.
    Rows are ordered by display name.

    :param client: The latest-version client; defaults to the process-wide one.
    :param check_latest: Look up each harness's newest published version now.
    :returns: One :class:`HarnessReportRow` per harness, e.g.
        ``HarnessReportRow(harness="claude", display="Claude", ...)``.
    """
    resolved_client = client or default_latest_version_client()
    probed = _probe_all()
    # Index-keyed: a plugin's install key can equal the id another row reports.
    sources = {str(index): harness.latest_source for index, harness in enumerate(probed)}
    lookups: dict[str, LatestVersionLookup | None] = (
        latest_versions_by_source(sources, resolved_client)
        if check_latest
        else cached_latest_versions_by_source(sources, resolved_client)
    )
    report: list[HarnessReportRow] = []
    for index, harness in enumerate(probed):
        lookup: LatestVersionLookup | None = lookups.get(str(index))
        latest_version = lookup.version if lookup is not None else None
        status = classify_harness_version(
            binary_present=harness.binary_present,
            installed=harness.installed_version,
            minimum=harness.minimum_version,
            latest=latest_version,
        )
        report.append(
            HarnessReportRow(
                harness=harness.harness,
                display=harness.display,
                installed_version=harness.installed_version,
                minimum_version=harness.minimum_version,
                latest_version=latest_version,
                latest_source=(
                    harness.latest_source.kind if harness.latest_source is not None else None
                ),
                latest_error=lookup.error if lookup is not None else None,
                latest_checked_at=(
                    _utc_iso(lookup.checked_at)
                    if lookup is not None and lookup.checked_at is not None
                    else None
                ),
                status=status,
                can_update=harness.updatable
                and status in (STATUS_TOO_OLD, STATUS_UPDATE_AVAILABLE),
                cannot_start=harness.cannot_start,
            )
        )
    return sorted(report, key=lambda row: row.display.casefold())
