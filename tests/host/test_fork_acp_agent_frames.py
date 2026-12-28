"""Fork tests: the host's side of the ACP agent frames."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from omnigent._fork import host_frames, patches
from omnigent.host.connect import HostProcess
from omnigent.host.frames import (
    HostAcpAgentsFrame,
    HostAcpAgentsResultFrame,
    HostFrame,
    decode_host_frame,
    encode_host_frame,
)

patches.install()


class _Host:
    """What the handler uses of a host process."""

    def __init__(self) -> None:
        self.sent: list[HostFrame] = []
        self.configured: dict[str, object] | None = None

    async def _run_host_subprocess_in_thread(self, operation: Callable[[], object]) -> object:
        return operation()

    _fresh_harness_state = staticmethod(HostProcess._fresh_harness_state)

    def _replace_capabilities(self, configured: dict[str, object], _gateway: object) -> None:
        self.configured = configured

    def _encode_frame(self, frame: HostFrame) -> str:
        return encode_host_frame(frame)

    async def _send_text(self, _socket: object, text: str) -> None:
        self.sent.append(decode_host_frame(text))


@pytest.fixture(autouse=True)
def config_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    return tmp_path


async def _ask(
    host: _Host, action: str, agent: dict[str, object] | None = None
) -> HostAcpAgentsResultFrame:
    frame = decode_host_frame(encode_host_frame(HostAcpAgentsFrame("r1", action, agent)))
    assert isinstance(frame, host_frames.REQUEST_FRAMES)
    await host_frames.handle_request(host, None, frame)  # type: ignore[arg-type]
    result = host.sent[-1]
    assert isinstance(result, host_frames.RESULT_FRAMES)
    assert isinstance(result, HostAcpAgentsResultFrame)
    return result


async def test_a_change_refreshes_the_hosts_readiness() -> None:
    host = _Host()
    form = {"id": None, "name": "Goose", "command": "goose acp", "env_passthrough": ["GOOSE_KEY"]}

    added = await _ask(host, "save", form)

    assert added.status == "ok"
    assert [agent["id"] for agent in added.agents or []] == ["goose"]
    # The host's map and the server's copy of it name the new agent at once.
    assert added.configured_harnesses is not None
    assert "acp:goose" in added.configured_harnesses
    assert host.configured is not None and "acp:goose" in host.configured

    deleted = await _ask(host, "delete", {"id": "goose"})

    assert deleted.agents == []
    assert "acp:goose" not in (deleted.configured_harnesses or {})


async def test_listing_and_a_refusal_leave_the_readiness_alone() -> None:
    host = _Host()

    listed = await _ask(host, "list")
    refused = await _ask(host, "save", {"id": None, "name": "Goose", "command": " "})

    assert (listed.status, listed.agents) == ("ok", [])
    assert refused.status == "refused"
    assert "command" in (refused.error or "")
    assert host.configured is None


async def test_an_unexpected_failure_names_no_detail(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # Built here, so no line of the traceback spells the value out.
    message = "-".join(("a line of config.yaml with sk", "secret"))

    def _fail() -> list[dict[str, object]]:
        raise OSError(message)

    monkeypatch.setattr("omnigent.onboarding.fork_acp_agents.listed_acp_agents", _fail)

    result = await _ask(_Host(), "list")

    assert result.status == "failed"
    assert "host's log" in (result.error or "")
    assert "OSError" in caplog.text
    assert "sk-secret" not in caplog.text
