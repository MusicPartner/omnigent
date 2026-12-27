"""Fork-owned setup overview tests, kept out of the upstream test module."""

from __future__ import annotations

import pytest

from tests.cli.test_configure_models import (
    _capture_setup_overview,
    _catalog_defaults,  # noqa: F401  (autouse fixture)
    _harnesses_installed,  # noqa: F401  (autouse fixture)
    _overview_row_names,
    isolated_config,  # noqa: F401  (fixture)
)


def _copilot_row(monkeypatch, *, gh_token, copilot_login, stored_token=False):
    """Return the Copilot overview row's (status, description) for the given logins."""
    from rich.text import Text

    for var in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("omnigent.onboarding.copilot_auth.copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(
        "omnigent.onboarding.copilot_auth.copilot_github_token_configured",
        lambda config=None: stored_token,
    )
    monkeypatch.setattr(
        "omnigent.onboarding.copilot_auth.gh_cli_github_token",
        lambda host=None: "gho_x" if gh_token else None,
    )
    monkeypatch.setattr("omnigent.onboarding.copilot_cli_login.IS_WINDOWS", True)
    monkeypatch.setattr(
        "omnigent.onboarding.copilot_cli_login.copilot_cli_login_present",
        lambda host=None: copilot_login,
    )
    options, selectable, descriptions, _, _max_visible = _capture_setup_overview(monkeypatch)
    index = _overview_row_names(options, selectable).index("GitHub Copilot")
    return Text.from_markup(options[index]).plain, Text.from_markup(descriptions[index]).plain


@pytest.mark.usefixtures("isolated_config")
@pytest.mark.parametrize(
    "gh_token,copilot_login,stored_token,status,description",
    [
        (True, False, False, "GitHub CLI login", ""),
        (False, True, False, "GitHub Copilot login", ""),
        (False, False, False, "Not configured", "Open to add the GitHub token."),
        (True, True, True, "GitHub token", ""),
    ],
)
def test_copilot_overview_row_accepts_cli_logins(
    monkeypatch, gh_token, copilot_login, stored_token, status, description
) -> None:
    """A gh or copilot login marks Copilot configured; a stored token still wins."""
    row_text, row_description = _copilot_row(
        monkeypatch, gh_token=gh_token, copilot_login=copilot_login, stored_token=stored_token
    )
    assert status in row_text
    assert row_description == description
