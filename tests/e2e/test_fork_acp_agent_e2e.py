"""An ACP agent from the host's ``acp:`` block works as well as the agents we know by name.

A real server, host and runner drive ``tests/_helpers/fork_acp_agent.py``. The session skips
approval cards for calls no policy has an opinion on, so a card here comes from the policy.
"""

from __future__ import annotations

import shlex
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import yaml

from omnigent.inner.acp_copilot_policy_hook import ASK_ALL_ENV
from tests._helpers import fork_acp_agent
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files, post_session_bundle, send_user_text

HARNESS = "acp:fake-agent"
SPEC = {
    "spec_version": 1,
    "name": "fake",
    "prompt": "Run what the user sends.",
    "executor": {
        "type": "omnigent",
        "config": {"harness": HARNESS, "permission_mode": "bypassPermissions"},
    },
}
# Denies a forced push, asks about a plain one and has no opinion on anything else.
POLICY = {
    "name": "guard",
    "type": "python",
    "handler": "omnigent.policies.builtins.orchestration.blast_radius",
    "factory_params": {"gate_pushes": True},
}

pytestmark = pytest.mark.timeout(240)  # the first test also starts the server and host


@dataclass
class Stack:
    client: httpx.Client
    host_id: str
    session_id: str
    workspace: Path
    copilot_folders: tuple[Path, ...]

    def snapshot(self) -> dict:
        return self.client.get(f"/v1/sessions/{self.session_id}").raise_for_status().json()

    def ran(self) -> list[str]:
        """The commands the agent went ahead with."""
        path = self.workspace / fork_acp_agent.RAN_FILE
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def run(self, command: str, answer: str = "decline") -> list[str]:
        """Send *command* and *answer* each approval card; return the cards' texts."""

        def finished_calls(snapshot: dict) -> int:
            return [item["type"] for item in snapshot["items"]].count("function_call_output")

        before = finished_calls(self.snapshot())
        cards: dict[str, str] = {}
        send_user_text(self.client, session_id=self.session_id, text=command)

        def finished() -> bool:
            snapshot = self.snapshot()
            assert snapshot["status"] != "failed", snapshot["last_task_error"]
            for card in snapshot["pending_elicitations"]:
                card_id = card["elicitation_id"]
                if card_id not in cards:
                    cards[card_id] = card["params"]["message"]
                    self.client.post(
                        f"/v1/sessions/{self.session_id}/elicitations/{card_id}/resolve",
                        json={"action": answer},
                    ).raise_for_status()
            return snapshot["status"] == "idle" and finished_calls(snapshot) > before

        poll_until(finished, timeout_s=90, interval_s=0.2)
        return list(cards.values())


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Stack]:
    root = tmp_path_factory.mktemp("fork-acp")
    server_config, host_config = root / "server-config", root / "host-config"
    server_config.mkdir()
    host_config.mkdir()
    command = shlex.join([sys.executable, fork_acp_agent.__file__])
    agents = [{"name": "Fake Agent", "command": command}]
    (host_config / "config.yaml").write_text(yaml.safe_dump({"acp": {"agents": agents}}))
    # A Copilot agent on this host would get the policy hook.
    pins = server_config / "server.yaml"
    pins.write_text(yaml.safe_dump({"acp_policy": {"all_tools": True}}))
    copilot_home = root / "copilot-home"
    with (
        server_runner(
            root / "stack",
            server_env={"OMNIGENT_CONFIG_HOME": str(server_config)},
            server_args=("--config", str(pins)),
        ) as processes,
        httpx.Client(base_url=processes.base_url, trust_env=False, timeout=60) as client,
    ):
        processes.start_host(
            env={
                "OMNIGENT_CONFIG_HOME": str(host_config),
                "USERPROFILE": str(processes.runner_home),
                "COPILOT_HOME": str(copilot_home),
                "COPILOT_GITHUB_TOKEN": "unused-test-token",
                "COPILOT_PROVIDER_API_KEY": "unused-test-key",
            }
        )
        created = post_session_bundle(
            client.post,
            "/v1/sessions",
            bundle_files({"config.yaml": yaml.safe_dump(SPEC).encode()}),
            metadata={"host_id": processes.host_id, "workspace": str(processes.workspace)},
        ).raise_for_status()
        session_id = created.json()["session_id"]
        client.post(f"/v1/sessions/{session_id}/policies", json=POLICY).raise_for_status()
        copilot_folders = (copilot_home, processes.runner_home / ".copilot")
        yield Stack(client, processes.host_id, session_id, processes.workspace, copilot_folders)


def _names(rows: list[dict]) -> dict[str, str]:
    return {row["id"]: row["displayName"] for row in rows}


def test_the_host_reports_the_agent_as_ready(stack: Stack) -> None:
    def configured() -> dict:
        row = stack.client.get(f"/v1/hosts/{stack.host_id}").raise_for_status().json()
        return row["configured_harnesses"] or {}

    poll_until(lambda: configured().get(HARNESS) is True)


def test_the_host_lists_the_models_before_a_session(stack: Stack) -> None:
    slug = HARNESS.removeprefix("acp:")
    path = f"/v1/hosts/{stack.host_id}/acp-model-options/{slug}"
    response = stack.client.get(path).raise_for_status()
    assert _names(response.json()["models"]) == fork_acp_agent.MODELS


def test_the_session_lists_the_models(stack: Stack) -> None:
    stack.run("git status")
    poll_until(lambda: _names(stack.snapshot()["model_options"]) == fork_acp_agent.MODELS)


@pytest.mark.parametrize(
    ("command", "answer", "card_count", "runs"),
    [
        ("git status", "decline", 0, True),
        ("git push --force", "accept", 0, False),
        ("git push origin main", "accept", 1, True),
        ("git push origin main", "decline", 1, False),
    ],
    ids=["no-opinion", "deny", "ask-approve", "ask-reject"],
)
def test_the_agent_obeys_policy_and_person(
    stack: Stack, command: str, answer: str, card_count: int, runs: bool
) -> None:
    before = stack.ran()
    cards = stack.run(command, answer)
    assert [command in card for card in cards] == [True] * card_count, cards
    assert stack.ran() == before + [command] * runs


def test_no_copilot_setting_reaches_the_agent(stack: Stack) -> None:
    stack.run("git status")
    reply = stack.snapshot()["items"][-1]["data"]["content"][0]["text"]
    names = reply.partition("\nEnvironment: ")[2].split()
    assert "PATH" in names, reply
    assert [n for n in names if n.startswith("COPILOT_") or n == ASK_ALL_ENV] == []
    # The host's version check of an installed Copilot leaves an empty folder.
    written = [path for folder in stack.copilot_folders for path in folder.rglob("*")]
    assert [path for path in written if path.is_file()] == []
