"""Fork tests: a host reports file mentions for built-in ACP agents without an ``acp:`` block."""

from __future__ import annotations

import pytest

# A new HostProcess imports this on a thread; loading it first keeps a quick test's
# teardown from finding it half imported.
import omnigent.runner.github_resource  # noqa: F401
from omnigent._fork import patches
from omnigent.host.connect import HostProcess
from omnigent.host.identity import HostIdentity
from omnigent.onboarding import fork_copilot_install

patches.install()


@pytest.mark.parametrize(
    "config", [{}, {"acp": None}], ids=["no acp key", "acp key with nothing below it"]
)
def test_the_built_in_agent_keeps_file_mentions(
    monkeypatch: pytest.MonkeyPatch, config: dict[str, object]
) -> None:
    monkeypatch.setattr("omnigent.onboarding.provider_config.load_config", lambda: config)
    monkeypatch.setattr(fork_copilot_install, "offers_copilot_cli", lambda: True)

    host = HostProcess(
        identity=HostIdentity(host_id="host_test", name="test-laptop"),
        server_url="http://localhost:8000",
    )

    assert host._workspace_file_mentions == {"acp:copilot-cli": True}


@pytest.mark.parametrize("readable", [True, False], ids=["not a mapping", "unreadable agents"])
def test_a_broken_acp_block_does_not_stop_the_host(
    monkeypatch: pytest.MonkeyPatch, readable: bool
) -> None:
    def unreadable(_config: object) -> dict[str, bool]:
        raise ValueError("bad agent entry")

    config = {"acp": "wrong" if readable else {"agents": {}}}
    monkeypatch.setattr("omnigent.onboarding.provider_config.load_config", lambda: config)
    if not readable:
        monkeypatch.setattr("omnigent.onboarding.acp_auth.acp_file_mentions_map", unreadable)

    host = HostProcess(
        identity=HostIdentity(host_id="host_test", name="test-laptop"),
        server_url="http://localhost:8000",
    )

    assert host._workspace_file_mentions == {}
