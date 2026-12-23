"""Lifecycle metadata of the fork's release flags.

The ``Feature`` members stay in ``omnigent/server/feature_flags.py``, which appends
these definitions to its registry.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from omnigent.server.feature_flags import FeatureDefinition


def fork_feature_definitions() -> tuple[FeatureDefinition, ...]:
    """Return one definition per fork release flag."""
    # Called while feature_flags is still importing, so its names are read here.
    from omnigent.server.feature_flags import Feature, FeatureDefinition

    return (
        FeatureDefinition(
            feature=Feature.PROJECT_CONNECTIONS,
            description=(
                "Project connections: a project names its harness's own model access for its "
                "sessions, with the connection routes, launch routing, model narrowing, "
                "config isolation and project rebinding"
            ),
            owner="server",
            review_by_release="0.27.0",
        ),
        FeatureDefinition(
            feature=Feature.CONNECTION_ATTRIBUTION_HEADERS,
            description=(
                "Send the project and session ids to a managed connection's gateway as "
                "reporting headers (LiteLLM tags and session id, Archestra session id)"
            ),
            owner="server",
            review_by_release="0.27.0",
            frontend_visible=False,
        ),
        FeatureDefinition(
            feature=Feature.ACP_POLICY_ALL_TOOLS,
            description=(
                "Send every Copilot CLI (ACP) tool call to TOOL_CALL policies when the server "
                "config sets acp_policy.all_tools"
            ),
            owner="runner",
            review_by_release="0.27.0",
            frontend_visible=False,
        ),
        FeatureDefinition(
            feature=Feature.RUNNER_POOL,
            description="Keep pre-started idle runner processes on a Windows host",
            owner="runner",
            review_by_release="0.27.0",
            frontend_visible=False,
        ),
        FeatureDefinition(
            feature=Feature.AZURE_DEVOPS_SERVER,
            description=(
                "Recognize on-premises Azure DevOps Server hosts listed in "
                "OMNIGENT_GIT_PROVIDER_AZURE_DEVOPS_HOSTS or the server config "
                "azure_devops.server_hosts"
            ),
            owner="runner",
            review_by_release="0.27.0",
            frontend_visible=False,
        ),
        FeatureDefinition(
            feature=Feature.CREDENTIALS_FAIL_CLOSED,
            description=(
                "Block a Cursor, Copilot or Antigravity session whose key stored by omnigent "
                "setup cannot be read, instead of running it on an inherited key"
            ),
            owner="runner",
            review_by_release="0.28.0",
            frontend_visible=False,
        ),
        FeatureDefinition(
            feature=Feature.OUTBOUND_PRIVACY,
            description=(
                "Stop usage telemetry, CLI update checks, the Databricks SDK auth fallback, and "
                "Claude Code, Codex and Copilot CLI telemetry and self-update traffic"
            ),
            owner="server",
            review_by_release="0.27.0",
            # The web reads it from app.py's fork flag list; upstream pins the frontend dict.
            frontend_visible=False,
        ),
        FeatureDefinition(
            feature=Feature.REQUEST_SECRET,
            description=(
                "Give SDK and ACP agents a request_secret tool whose value never enters "
                "the session"
            ),
            owner="runner",
            review_by_release="0.28.0",
            frontend_visible=False,
        ),
        FeatureDefinition(
            feature=Feature.UNATTENDED_SESSIONS,
            description="Offer Copilot modes and reject policy ASK in automatic review",
            owner="server",
            review_by_release="0.33.0",
        ),
    )
