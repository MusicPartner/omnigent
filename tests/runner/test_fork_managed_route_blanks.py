"""A managed session clears every provider setting the host's own default could have made."""

from __future__ import annotations

import inspect
import re

import pytest

from omnigent.inner import copilot_provider
from omnigent.runner import harness_connection
from omnigent.runtime import workflow

# Settings that choose no provider and carry no credential of one.
_KEPT = {
    "claude": """AGENT_NAME BUNDLE_DIR CONTEXT_WINDOW CREDENTIAL_ENV_NAMES CWD MODEL OS_ENV
        PERMISSION_MODE RETRY_POLICY SKILLS_FILTER SYSTEM_PROMPT_PRESET""",
    "codex": """AGENT_NAME BUNDLE_DIR CWD DISABLE_NATIVE_TOOLS ENABLE_WEB_SEARCH MODEL OS_ENV
        RETRY_POLICY SKILLS_FILTER WIRE_API""",
    # The profile is read only in gateway mode, which is cleared; the GitHub sign-in stays the
    # session's Copilot account and is never sent to the connection's gateway.
    "copilot": """AGENT_NAME BUNDLE_DIR CWD DATABRICKS_PROFILE GITHUB_HOST GITHUB_TOKEN MODEL
        OS_ENV SKILLS_FILTER""",
}


@pytest.mark.parametrize(
    ("family", "prefix", "cleared"),
    [
        (
            "claude",
            "HARNESS_CLAUDE_SDK_",
            harness_connection._SETUP_TRANSPORT_ENVS["claude"],
        ),
        ("codex", "HARNESS_CODEX_", harness_connection._SETUP_TRANSPORT_ENVS["codex"]),
        ("copilot", "HARNESS_COPILOT_", copilot_provider._TRANSPORT_ENVS),
    ],
)
def test_every_harness_setting_upstream_makes_is_cleared_or_known(
    family: str, prefix: str, cleared: tuple[str, ...]
) -> None:
    made = set(re.findall(rf'"({prefix}[A-Z_]+)"', inspect.getsource(workflow)))
    kept = {prefix + name for name in _KEPT[family].split()}
    assert made == set(cleared) | kept
