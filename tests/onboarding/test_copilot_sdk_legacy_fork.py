"""Fork-owned tests for the leftover legacy Copilot SDK message, kept out of the upstream file."""

from __future__ import annotations

import pytest

from omnigent import cli_config
from omnigent.onboarding import copilot_auth, copilot_sdk_distribution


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
