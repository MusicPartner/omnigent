"""Fork tests: the Copilot SDK and Copilot CLI install specs, probes and readiness.

Covers the leaf module and the patch-registry wrappers around the upstream
harness-install functions. The web install route is covered in
``tests/server/integration/test_fork_hosts_install_copilot.py``.
"""

from __future__ import annotations

import pytest

from omnigent import _platform
from omnigent._fork import patches
from omnigent.onboarding import fork_copilot_install as leaf
from omnigent.onboarding import harness_install as install
from omnigent.onboarding.copilot_auth import copilot_install_command
from omnigent.windows_prerequisites import winget_argv

patches.install()


@pytest.fixture()
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", True)


@pytest.fixture()
def not_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", False)


def test_sdk_spec_installs_the_copilot_extra_without_a_binary_lookup() -> None:
    spec = leaf.copilot_sdk_install_spec()
    assert spec.display == "Copilot SDK"
    assert spec.package is None
    assert spec.install_command == tuple(copilot_install_command())


def test_cli_spec_uses_winget_on_windows(windows: None) -> None:
    spec = leaf.copilot_cli_install_spec()
    assert spec.binary == "copilot"
    assert spec.install_command == tuple(winget_argv("install", "GitHub.Copilot"))
    assert spec.install_hint == "winget install GitHub.Copilot"


def test_cli_spec_is_manual_off_windows(not_windows: None) -> None:
    spec = leaf.copilot_cli_install_spec()
    assert spec.install_command is None
    assert spec.install_hint is not None


@pytest.mark.parametrize("is_windows", [True, False], ids=["windows", "elsewhere"])
def test_server_allowlist_includes_the_cli_on_every_platform(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool
) -> None:
    # A Linux server container must still offer the CLI to a Windows host.
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    assert leaf.fork_installable_harnesses() == frozenset({"copilot", "acp:copilot-cli"})


@pytest.mark.parametrize(
    ("harness", "is_windows", "expected"),
    [
        ("copilot", False, "copilot"),
        ("acp:copilot-cli", True, "acp:copilot-cli"),
        ("acp:copilot-cli", False, None),
        ("claude-sdk", True, None),
    ],
)
def test_install_key_resolves_only_the_copilot_ids_it_may_install(
    monkeypatch: pytest.MonkeyPatch, harness: str, is_windows: bool, expected: str | None
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    assert leaf.fork_install_key(harness) == expected


def test_upstream_ids_keep_their_install_keys() -> None:
    assert install.ui_install_key("claude") == "anthropic"
    assert "claude" in install.ui_installable_harnesses()
    assert install.ui_install_key("copilot") == "copilot"
    assert "copilot" in install.ui_installable_harnesses()


def test_setup_steps_offer_one_click_install_for_the_sdk() -> None:
    steps = install.ui_setup_steps("copilot")
    assert [(s.kind, s.title, s.action, s.status_key) for s in steps] == [
        ("install", "Install Copilot SDK", "install", "installed")
    ]


def test_setup_steps_offer_install_for_the_cli_on_windows(windows: None) -> None:
    steps = install.ui_setup_steps("acp:copilot-cli")
    assert [s.action for s in steps] == ["install"]


def test_setup_steps_stay_manual_for_the_cli_off_windows(not_windows: None) -> None:
    steps = install.ui_setup_steps("acp:copilot-cli")
    assert [s.action for s in steps] == ["setup"]


def test_sdk_install_refuses_a_legacy_install_without_uninstalling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(leaf, "copilot_legacy_sdk_installed", lambda: True)

    def _must_not_install() -> bool:
        raise AssertionError("a legacy install must not be installed over")

    monkeypatch.setattr(leaf, "install_copilot_sdk", _must_not_install)
    result = leaf.install_copilot_sdk_for_host()
    assert result == install.HarnessInstallResult(
        False, "Run `pip uninstall github-copilot-sdk` first, then reinstall"
    )


@pytest.mark.parametrize("landed", [True, False], ids=["installed", "not-installed"])
def test_sdk_install_reports_whether_the_extra_landed(
    monkeypatch: pytest.MonkeyPatch, landed: bool
) -> None:
    monkeypatch.setattr(leaf, "copilot_legacy_sdk_installed", lambda: False)
    monkeypatch.setattr(leaf, "install_copilot_sdk", lambda *_a, **_k: landed)
    result = leaf.install_copilot_sdk_for_host()
    assert result.installed is landed
    assert (result.reason is None) is landed


def test_web_sdk_install_ends_before_the_server_stops_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # pip (600 s) plus the runtime download (600 s) outlasted the 420 s server
    # wait, and a retry then started a second install.
    from omnigent.onboarding import copilot_auth
    from omnigent.server.routes import hosts

    runs: list[tuple[list[str], float]] = []

    def _run(argv: list[str], *, check: bool, timeout: float) -> None:
        runs.append((argv, timeout))

    monkeypatch.setattr(leaf, "copilot_legacy_sdk_installed", lambda: False)
    monkeypatch.setattr(copilot_auth.subprocess, "run", _run)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: True)

    assert leaf.install_copilot_sdk_for_host() == install.HarnessInstallResult(True, None)
    assert [argv for argv, _ in runs] == [copilot_install_command()]
    assert sum(t for _, t in runs) < hosts._INSTALL_HARNESS_TIMEOUT_S


def test_web_sdk_install_refuses_a_second_install_while_one_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nested: list[install.HarnessInstallResult] = []

    def _install(*_a: object, **_k: object) -> bool:
        nested.append(leaf.install_copilot_sdk_for_host())
        return True

    monkeypatch.setattr(leaf, "copilot_legacy_sdk_installed", lambda: False)
    monkeypatch.setattr(leaf, "install_copilot_sdk", _install)

    assert leaf.install_copilot_sdk_for_host().installed is True
    assert nested == [
        install.HarnessInstallResult(False, "the Copilot SDK is already being installed")
    ]
    # The lock is released, so a later install runs again.
    assert leaf.install_copilot_sdk_for_host().installed is True


def test_try_install_routes_the_copilot_sdk_to_the_leaf(monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = install.HarnessInstallResult(True, None)
    monkeypatch.setattr(leaf, "install_copilot_sdk_for_host", lambda: sentinel)
    assert install.try_install_harness_cli("copilot") is sentinel


def test_sdk_probe_reports_installed_version(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.onboarding import copilot_auth

    monkeypatch.setattr(leaf, "copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(copilot_auth, "_dist_version", lambda name: "2.1.0")
    assert install.harness_cli_installed("copilot") is True
    assert install.harness_cli_version("copilot") == ("2.1.0", None)


def test_sdk_probe_reports_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(leaf, "copilot_sdk_installed", lambda: False)
    assert install.harness_cli_installed("copilot") is False
    assert install.harness_cli_version("copilot") == (None, None)


def test_cli_probe_checks_its_binary_on_path(
    windows: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install, "resolve_cli_binary", lambda name: None)
    assert install.harness_cli_installed("acp:copilot-cli") is False
    assert install.missing_harness_cli("acp:copilot-cli") is not None


def test_readiness_marks_a_configured_cli_without_its_binary_as_binary_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(leaf, "resolve_cli_binary", lambda name: None)
    readiness = {"acp:copilot-cli": True, "claude": True}
    assert leaf.fork_readiness(readiness) == {
        "acp:copilot-cli": "binary-missing",
        "claude": True,
    }


def test_readiness_keeps_a_configured_cli_whose_binary_resolves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(leaf, "resolve_cli_binary", lambda name: "C:/copilot.exe")
    readiness = {"acp:copilot-cli": True}
    assert leaf.fork_readiness(readiness) == {"acp:copilot-cli": True}


def test_readiness_does_not_add_an_unconfigured_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(leaf, "resolve_cli_binary", lambda name: None)
    assert leaf.fork_readiness({"claude": True}) == {"claude": True}
