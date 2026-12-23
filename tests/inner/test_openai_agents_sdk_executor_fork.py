"""Fork-owned tests for the OpenAI Agents SDK executor."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.inner.openai_agents_sdk_executor import OpenAIAgentsSDKExecutor
from omnigent.spec.types import RetryPolicy


@pytest.mark.skipif(os.name != "nt", reason="Windows has no sh to run the gateway auth command")
def test_gateway_turn_without_sh_reports_the_auth_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Without ``sh`` or a Databricks profile the executor is refused, naming both."""
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(OSError, match=r"requires a Databricks profile.*no 'sh'"):
        OpenAIAgentsSDKExecutor(
            model="databricks-gpt-6-astra",
            gateway_host="http://127.0.0.1:9",
            base_url_override="http://127.0.0.1:9/v1",
            gateway_auth_command="printf %s mock-token",
            retry_policy=RetryPolicy(max_retries=0),
        )
