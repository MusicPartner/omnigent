"""A scheduled run of an ACP agent that asks before a tool ends without a person.

A real server, host and runner drive ``tests/_helpers/fork_acp_agent.py``; no policy is set, so
the only question is the agent's own.
"""

from __future__ import annotations

import contextlib
import shlex
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import yaml

from tests._helpers import fork_acp_agent
from tests._helpers.polling import poll_until
from tests._helpers.server_runner import server_runner
from tests._helpers.session import bundle_files, post_session_bundle, send_user_text

SPEC = {
    "spec_version": 1,
    "name": "fake",
    "prompt": "Run what the user sends.",
    "executor": {"type": "omnigent", "config": {"harness": "acp:fake-agent"}},
}

pytestmark = pytest.mark.timeout(240)  # the first test of a flag also starts the server and host


@dataclass
class Stack:
    client: httpx.Client
    task_id: str
    workspace: Path
    unattended: bool

    def snapshot(self, session_id: str) -> dict:
        return self.client.get(f"/v1/sessions/{session_id}").raise_for_status().json()

    def start_run(self) -> str:
        """Run the scheduled task now; return the session of the run."""
        path = f"/v1/scheduled-tasks/{self.task_id}"
        run_id = self.client.post(f"{path}/run").raise_for_status().json()["run_id"]

        sessions: list[str] = []

        def has_session() -> bool:
            runs = self.client.get(f"{path}/runs").raise_for_status().json()["runs"]
            sessions[:] = [run["conversation_id"] for run in runs if run["id"] == run_id]
            return bool(sessions and sessions[0])

        poll_until(has_session, timeout_s=90)
        return sessions[0]

    def finish(self, session_id: str, calls: int, answer: str | None = None) -> list[dict]:
        """Wait for the *calls*-th tool result; return the cards shown, each sent *answer*."""
        cards: dict[str, dict] = {}

        def finished() -> bool:
            snapshot = self.snapshot(session_id)
            assert snapshot["status"] != "failed", snapshot["last_task_error"]
            for card in snapshot["pending_elicitations"]:
                card_id = card["elicitation_id"]
                if card_id not in cards:
                    cards[card_id] = card
                    assert answer, f"nobody is there to answer {card['params']['message']}"
                    self.client.post(
                        f"/v1/sessions/{session_id}/elicitations/{card_id}/resolve",
                        json={"action": "accept", "content": {"answer": answer}},
                    ).raise_for_status()
            done = [item["type"] for item in snapshot["items"]].count("function_call_output")
            return snapshot["status"] == "idle" and done >= calls

        poll_until(finished, timeout_s=90, interval_s=0.2)
        return list(cards.values())

    def reply(self, session_id: str) -> str:
        return self.snapshot(session_id)["items"][-1]["data"]["content"][0]["text"]

    def ran(self) -> list[str]:
        path = self.workspace / fork_acp_agent.RAN_FILE
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    @contextlib.contextmanager
    def watched(self, session_id: str) -> Iterator[None]:
        """Keep the session open the way the terminal view of a person does."""
        opened, closed = threading.Event(), threading.Event()

        def watch() -> None:
            with self.client.stream(
                "GET",
                f"/v1/sessions/{session_id}/stream",
                headers={"x-omnigent-viewer": "repl"},
                timeout=None,
            ) as response:
                for _ in response.iter_lines():
                    opened.set()
                    if closed.is_set():
                        return

        thread = threading.Thread(target=watch, daemon=True)
        thread.start()
        assert opened.wait(30), "the session stream never opened"
        try:
            yield
        finally:
            closed.set()
            thread.join(30)


@pytest.fixture(scope="module", params=[True, False], ids=["flag-on", "flag-off"])
def stack(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Stack]:
    root = tmp_path_factory.mktemp("fork-acp-unattended")
    server_config, host_config = root / "server-config", root / "host-config"
    server_config.mkdir()
    host_config.mkdir()
    command = shlex.join([sys.executable, fork_acp_agent.__file__])
    agents = [{"name": "Fake Agent", "command": command}]
    (host_config / "config.yaml").write_text(yaml.safe_dump({"acp": {"agents": agents}}))
    server_env = {
        "OMNIGENT_CONFIG_HOME": str(server_config),
        "OMNIGENT_FEATURES": "unattended_sessions" if request.param else "",
    }
    with (
        server_runner(root / "stack", server_env=server_env) as processes,
        httpx.Client(base_url=processes.base_url, trust_env=False, timeout=60) as client,
    ):
        processes.start_host(
            env={
                "OMNIGENT_CONFIG_HOME": str(host_config),
                "USERPROFILE": str(processes.runner_home),
            }
        )
        placement = {"host_id": processes.host_id, "workspace": str(processes.workspace)}
        source = post_session_bundle(
            client.post,
            "/v1/sessions",
            bundle_files({"config.yaml": yaml.safe_dump(SPEC).encode()}),
            metadata=placement,
        ).raise_for_status()
        agent = client.get(f"/v1/sessions/{source.json()['session_id']}").raise_for_status()
        task = client.post(
            "/v1/scheduled-tasks",
            json={
                "name": "Status",
                "prompt": "git status",
                "rrule": "FREQ=DAILY",
                "timezone": "UTC",
                "agent_id": agent.json()["agent_id"],
                **placement,
            },
        ).raise_for_status()
        yield Stack(client, task.json()["id"], processes.workspace, request.param)


def test_a_scheduled_run_ends_and_a_watching_person_still_decides(stack: Stack) -> None:
    session_id = stack.start_run()
    # The agent takes the last line of the scheduled run's prompt as the command it asks for.
    if not stack.unattended:
        # As before: the card waits for a person, who is the one to end the run.
        (card,) = stack.finish(session_id, 1, "Allow once")
        assert stack.reply(session_id).startswith("Allowed: ")
        assert "Reason:" not in stack.reply(session_id)
        return

    assert stack.finish(session_id, 1) == []
    assert stack.reply(session_id).startswith("Refused: ")
    reason = "Nobody is watching this session, so the question was answered no."
    assert f"\nReason: {reason}\n" in stack.reply(session_id)
    assert stack.ran() == []

    with stack.watched(session_id):
        send_user_text(stack.client, session_id=session_id, text="git log")
        (card,) = stack.finish(session_id, 2, "Allow once")
    assert "git log" in card["params"]["message"]
    assert stack.reply(session_id).startswith("Allowed: git log\nModel: ")
    assert stack.ran() == ["git log"]
