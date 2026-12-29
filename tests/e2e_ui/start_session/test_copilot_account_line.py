"""E2E: each Copilot card on Settings → Harnesses names one GitHub account and lists the rest.

The terminal and the ACP agent have a card and share one sign-in. A stubbed host reports one login
in two places and a second login, so the real UI runs without a Copilot account.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

_HOST_ID = "host_copilot"
_HARNESSES = ("copilot-native", "copilot", "acp:copilot-cli")


def _sign_in(source: str, login: str, *marks: str) -> dict[str, str]:
    return {
        "id": f"github:{source}",
        "label": f"GitHub account {login}",
        "auth_type": ", ".join([source, *marks]),
    }


# The host marks the account its sessions sign in with.
_ACCOUNT = {
    "kind": "providers",
    "providers": [
        _sign_in("apps.json", "example-user"),
        _sign_in("credential-store:second-login", "second-login", "used by sessions"),
        _sign_in("credential-store:example-user", "example-user"),
    ],
}


def _stub_host(page: Page) -> None:
    page.route(
        "**/v1/info",
        lambda route: route.fulfill(
            json={
                "accounts_enabled": False,
                "single_user": True,
                "needs_setup": False,
                "features": {"harness_install": True},
                "harness_install_enabled": True,
                "installable_harnesses": [],
            }
        ),
    )
    page.route(
        "**/v1/hosts",
        lambda route: route.fulfill(
            json={
                "hosts": [
                    {
                        "host_id": _HOST_ID,
                        "name": "e2e-host",
                        "owner": "e2e",
                        "status": "online",
                        "configured_harnesses": dict.fromkeys(_HARNESSES, True),
                        "harness_accounts": {"copilot": _ACCOUNT, "acp:copilot-cli": _ACCOUNT},
                    }
                ]
            }
        ),
    )
    page.route(
        "**/v1/harnesses",
        lambda route: route.fulfill(json={"data": [], "setup_steps": {}}),
    )
    page.route(
        f"**/v1/hosts/{_HOST_ID}/harnesses/report",
        lambda route: route.fulfill(status=409, json={"code": "harness_report_unsupported"}),
    )


# Like the Claude and Codex SDKs, the Copilot SDK has no card of its own.
@pytest.mark.parametrize("harness", ["copilot-native", "acp:copilot-cli"])
def test_copilot_card_names_one_account_and_lists_both(
    page: Page, live_server: str, harness: str
) -> None:
    _stub_host(page)
    page.goto(f"{live_server}/settings/harnesses")

    card = page.get_by_test_id(f"harness-card-{harness}")
    expect(card).to_contain_text("GitHub account second-login +1 more")
    expect(card).not_to_contain_text("example-user")

    # The click opens the list and stays on the grid, though the line sits in the card's link.
    card.get_by_role("button", name="+1 more account").click()
    expect(page.get_by_role("tooltip").get_by_role("listitem")).to_have_text(
        [
            "second-login · in use without a model connection",
            "example-user",
        ]
    )
    expect(page).to_have_url(re.compile(r"/settings/harnesses$"))
