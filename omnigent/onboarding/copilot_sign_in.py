"""The sign-in a Copilot CLI or editor plugin left on this host (fork feature).

The adapter reads only the fork's own sign-in sources. The sources upstream knows (token
variables, the setup-stored token, ``gh auth token``) stay in
:mod:`omnigent.onboarding.copilot_auth`, which the runtime resolves first.
"""

from __future__ import annotations

from dataclasses import dataclass

from omnigent.model_routes import SignInToken
from omnigent.onboarding.copilot_cli_login import copilot_cli_login_present
from omnigent.runner.copilot_github_token import find_copilot_sign_in

_GITHUB_HOST = "github.com"


@dataclass(frozen=True)
class CopilotSignIn:
    """The ``github.com`` token in the CLI's or an editor's ``apps.json``, and the CLI login."""

    family: str = "copilot"

    def token(self, *, host: str | None = None) -> SignInToken | None:
        """The stored ``github.com`` token; ``None`` for another *host* or no sign-in."""
        if host not in (None, _GITHUB_HOST):
            return None
        found = find_copilot_sign_in()
        if found is None:
            return None
        return SignInToken(found.token, _GITHUB_HOST, "vendor-login", found.login)

    def present(self, *, host: str | None = None) -> bool:
        """Whether ``copilot login`` recorded a user, for *host* when given."""
        return copilot_cli_login_present(host)


COPILOT_SIGN_IN = CopilotSignIn()
