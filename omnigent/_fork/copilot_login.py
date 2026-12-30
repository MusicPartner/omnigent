"""Copilot sign-in in readiness, session start and the launch picker's model list."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register


def _copilot_cli_login_readiness(original: Any, module: Any) -> Any:
    from omnigent.onboarding import copilot_cli_login

    return copilot_cli_login.wrap_harness_availability(original)


def _copilot_login_hint(original: Any, module: Any) -> Any:
    from omnigent.onboarding import copilot_cli_login

    return copilot_cli_login.wrap_ensure_session(original)


def _copilot_login_before_gh(original: Any, module: Any) -> Any:
    from omnigent.onboarding import copilot_cli_login

    return copilot_cli_login.wrap_ambient_github_token(original)


def _copilot_model_options(original: Any, module: Any) -> Any:
    from omnigent.inner import copilot_models

    return copilot_models.wrap_handle_model_options(original)


register(
    Patch(
        "omnigent.onboarding.harness_readiness",
        "_harness_availability",
        _copilot_cli_login_readiness,
        "68278c96b6b52b3a",
        "count a `copilot login` session as a Copilot credential when no token resolves",
    )
)
register(
    Patch(
        "omnigent.inner.copilot_executor",
        "CopilotExecutor._ensure_session",
        _copilot_login_hint,
        "df0bb67abcd3a8b5",
        "tell a token-less user to run `copilot login` when the session cannot start",
        layer=1,
    )
)
register(
    Patch(
        "omnigent.inner.copilot_executor",
        "_ambient_github_token",
        _copilot_login_before_gh,
        "d0e85b88c349d726",
        "use a `copilot login` session before the `gh` CLI token, in the Copilot CLI's order",
    )
)


def _refused_token_in_a_terminal(original: Any, module: Any) -> Any:
    from omnigent._fork.copilot_routes import explain_terminal_refusal

    return explain_terminal_refusal(original, module)


register(
    Patch(
        "omnigent.harnesses.copilot_native.forwarder",
        "_post_external_session_status",
        _refused_token_in_a_terminal,
        "5b42bd3aa857d2eb",
        "tell how to replace a stored GitHub token that GitHub refuses in the terminal",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "HostProcess._handle_model_options",
        _copilot_model_options,
        "60746351dcb2b5be",
        "list the Copilot account's models in the launch picker instead of failing as unsupported",
        layer=1,
    )
)
