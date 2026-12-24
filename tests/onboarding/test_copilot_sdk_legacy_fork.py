"""Fork-owned tests for which Copilot SDK is installed and how it is installed."""

from __future__ import annotations

import pytest

from omnigent import cli_config
from omnigent.onboarding import (
    copilot_auth,
    copilot_sdk_distribution,
    extra_install,
    fork_copilot_install,
)
from omnigent.onboarding.copilot_auth import copilot_sdk_installed, install_copilot_sdk


def _stub_installed_distributions(monkeypatch: pytest.MonkeyPatch, present: set[str]) -> None:
    """Report only the named distributions as installed, at version 2.0.0."""

    def _version(name: str) -> str:
        if name not in present:
            raise copilot_sdk_distribution.importlib.metadata.PackageNotFoundError(name)
        return "2.0.0"

    monkeypatch.setattr(copilot_sdk_distribution.importlib.metadata, "version", _version)


@pytest.mark.parametrize(
    ("present", "expected"),
    [
        ({"github-copilot-sdk"}, True),
        ({"microsoft-copilot-sdk", "github-copilot-sdk"}, True),
        ({"microsoft-copilot-sdk"}, False),
        (set(), False),
    ],
    ids=["legacy-only", "mixed", "sdk2-only", "none"],
)
def test_copilot_legacy_sdk_installed_detects_the_legacy_distribution(
    monkeypatch: pytest.MonkeyPatch, present: set[str], expected: bool
) -> None:
    """The legacy distribution is reported whether or not SDK 2 sits beside it."""
    _stub_installed_distributions(monkeypatch, present)
    assert copilot_sdk_distribution.copilot_legacy_sdk_installed() is expected


def test_setup_prompt_names_the_uninstall_and_offers_no_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mixed install gets the uninstall instruction, not another install attempt."""
    _stub_installed_distributions(monkeypatch, {"microsoft-copilot-sdk", "github-copilot-sdk"})

    def _must_not_install() -> bool:
        raise AssertionError("a mixed install must not offer the extra install")

    monkeypatch.setattr(copilot_auth, "install_copilot_sdk", _must_not_install)
    status = cli_config._prompt_install_copilot()
    assert status is not None
    assert "pip uninstall github-copilot-sdk" in status


def _set_sdk_version(
    monkeypatch: pytest.MonkeyPatch, sdk_version: str | None, legacy_version: str | None = None
) -> None:
    """Stub installed SDK 2 and legacy SDK versions (``None`` = absent)."""
    versions = {"microsoft-copilot-sdk": sdk_version, "github-copilot-sdk": legacy_version}

    def _version(name: str) -> str:
        if versions[name] is None:
            raise copilot_auth.importlib.metadata.PackageNotFoundError(name)
        return versions[name]

    monkeypatch.setattr(copilot_auth.importlib.metadata, "version", _version)


@pytest.mark.parametrize(
    ("sdk_version", "legacy_version", "expected"),
    [
        ("2.0.0", None, True),
        ("2.3.1", None, True),
        ("2.0.0", "1.0.0", False),
        (None, "1.0.0", False),
        ("1.0.0", None, False),
        ("3.0.0", None, False),
        (None, None, False),
    ],
)
def test_copilot_sdk_installed_requires_sdk2_distribution(
    monkeypatch: pytest.MonkeyPatch,
    sdk_version: str | None,
    legacy_version: str | None,
    expected: bool,
) -> None:
    """Only a clean ``microsoft-copilot-sdk`` 2.x install counts, even when ``copilot`` imports."""
    _set_sdk_version(monkeypatch, sdk_version, legacy_version)
    monkeypatch.setattr(copilot_auth.importlib.util, "find_spec", lambda name: object())
    assert copilot_sdk_installed() is expected


def test_install_copilot_sdk_runs_command_then_rechecks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shells the install argv, then reports the post-install detection verdict.

    Mocks the subprocess (never really installs): the SDK "appears" only after
    the install runs, so the function must re-check and return True.
    """
    import subprocess

    calls: list[list[str]] = []
    state = {"installed": False}

    def _run(argv: list[str], *, check: bool = False, timeout: float | None = None):
        calls.append(argv)
        state["installed"] = True
        return subprocess.CompletedProcess(args=argv, returncode=0)

    monkeypatch.setattr(extra_install, "_is_uv_tool_install", lambda: False)
    monkeypatch.setattr(extra_install.shutil, "which", lambda name: None)
    monkeypatch.setattr(copilot_auth.subprocess, "run", _run)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: state["installed"])

    assert install_copilot_sdk() is True
    assert calls == [
        [extra_install.sys.executable, "-P", "-m", "pip", "install", "omnigent[copilot]"],
        fork_copilot_install._RUNTIME_COMMAND,
    ]
