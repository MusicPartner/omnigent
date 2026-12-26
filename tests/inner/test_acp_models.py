"""Fork-owned tests: the model list an ``acp:<slug>`` agent advertises."""

from __future__ import annotations

import asyncio
import sys
import textwrap
import time
from pathlib import Path

import psutil
import pytest

from omnigent.host.connect import HostModelOptionsFrame
from omnigent.inner import acp_copilot_policy_hook, acp_models
from omnigent.inner.acp_executor import AcpAgentConfig
from omnigent.onboarding.acp_auth import AcpAgentEntry
from tests.host.test_connect import _cleanup_host, _make_host_process

_AGENT_SOURCE = textwrap.dedent(
    """
    import json, os, sys, time
    mode = os.environ.get("FAKE_ACP_MODE", "models")
    marker = os.environ.get("FAKE_ACP_MARKER")
    if marker:
        open(marker, "w").write(str(os.getpid()))
    for line in sys.stdin:
        msg = json.loads(line)
        method, rid = msg.get("method"), msg.get("id")
        if method == "initialize":
            result = {"protocolVersion": 1, "agentCapabilities": {}}
        elif method == "session/new":
            if mode == "hang":
                time.sleep(60)
            result = {"sessionId": "s1"}
            if mode == "models":
                result["models"] = {
                    "currentModelId": "fast",
                    "availableModels": [
                        {"modelId": "fast", "name": "Fast"},
                        {"modelId": "deep"},
                    ],
                }
            elif mode == "options":
                result["configOptions"] = [
                    {"id": "mode", "currentValue": "a", "options": []},
                    {
                        "id": "model",
                        "category": "model",
                        "currentValue": "m2",
                        "options": [
                            {"value": "m1", "name": "One"},
                            {"group": "g", "options": [{"value": "m2", "name": "Two"}]},
                        ],
                    },
                ]
            elif mode == "error":
                print(json.dumps({"jsonrpc": "2.0", "id": rid,
                                  "error": {"code": -1, "message": "boom"}}), flush=True)
                continue
        else:
            result = {}
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}), flush=True)
    """
)


@pytest.fixture(autouse=True)
def _agent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    script = tmp_path / "fake_acp_agent.py"
    script.write_text(_AGENT_SOURCE, encoding="utf-8")
    command = f'"{sys.executable}" "{script}"'
    entry = AcpAgentEntry(
        slug="fake",
        name="Fake",
        command=command,
        env_passthrough=("FAKE_ACP_MODE", "FAKE_ACP_MARKER"),
    )
    monkeypatch.setattr(
        "omnigent.onboarding.acp_auth.resolve_acp_agent",
        lambda slug, config=None: entry if slug == "fake" else None,
    )
    monkeypatch.setattr(acp_models, "_recent_failures", {})
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))
    return tmp_path


async def test_models_shape_marks_the_current_model_as_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_ACP_MODE", "models")
    assert await acp_models.acp_model_rows("acp:fake") == [
        {"id": "fast", "model": "fast", "displayName": "Fast", "isDefault": True},
        {"id": "deep", "model": "deep", "displayName": "deep"},
    ]


async def test_config_option_shape_flattens_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_ACP_MODE", "options")
    assert await acp_models.acp_model_rows("acp:fake") == [
        {"id": "m1", "model": "m1", "displayName": "One"},
        {"id": "m2", "model": "m2", "displayName": "Two", "isDefault": True},
    ]


async def test_no_models_or_unknown_agent_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_ACP_MODE", "none")
    assert await acp_models.acp_model_rows("acp:fake") is None
    assert await acp_models.acp_model_rows("acp:missing") is None


async def test_failure_and_timeout_back_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FAKE_ACP_MODE", "error")
    assert await acp_models.acp_model_rows("acp:fake") is None
    assert len(acp_models._recent_failures) == 1
    # Within the backoff window a healthy agent is not probed.
    monkeypatch.setenv("FAKE_ACP_MODE", "models")
    assert await acp_models.acp_model_rows("acp:fake") is None
    monkeypatch.setattr(acp_models, "FAILURE_RETRY_AFTER_S", 0.0)
    assert await acp_models.acp_model_rows("acp:fake") is not None
    assert acp_models._recent_failures == {}

    monkeypatch.setattr(acp_models, "FAILURE_RETRY_AFTER_S", 60.0)
    monkeypatch.setattr(acp_models, "LIST_MODELS_TIMEOUT_S", 1.0)
    monkeypatch.setenv("FAKE_ACP_MODE", "hang")
    monkeypatch.setattr(
        "omnigent.models.model_catalog_store.fingerprint_of", lambda *parts: "hang-key"
    )
    assert await acp_models.acp_model_rows("acp:fake") is None
    assert "hang-key" in acp_models._recent_failures


async def test_a_new_program_or_another_user_asks_the_agent_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    program = tmp_path / "copilot.exe"
    program.write_text("one")
    user = "first"
    probed: list[str] = []

    async def probe(_config: AcpAgentConfig) -> list[dict[str, object]]:
        probed.append(user)
        return [{"id": user, "model": user, "displayName": user}]

    monkeypatch.setattr(acp_models, "_probe", probe)
    config = AcpAgentConfig(command=f"{program} --acp")

    async def listed() -> list[str]:
        rows = await acp_models.acp_model_rows("copilot-native", config, user=user)
        return [str(row["id"]) for row in rows or []]

    assert await listed() == await listed() == ["first"]
    user = "second"
    assert await listed() == ["second"]
    program.write_text("an update")
    assert await listed() == ["second"]
    assert probed == ["first", "second", "second"]


async def test_second_call_is_served_from_the_catalog(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker = tmp_path / "pid.txt"
    monkeypatch.setenv("FAKE_ACP_MODE", "models")
    monkeypatch.setenv("FAKE_ACP_MARKER", str(marker))
    assert await acp_models.acp_model_rows("acp:fake") is not None
    marker.unlink()
    assert await acp_models.acp_model_rows("acp:fake") is not None
    assert not marker.exists()  # no second agent was started


async def test_agent_process_is_terminated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    marker = tmp_path / "pid.txt"
    monkeypatch.setenv("FAKE_ACP_MODE", "models")
    monkeypatch.setenv("FAKE_ACP_MARKER", str(marker))
    assert await acp_models.acp_model_rows("acp:fake") is not None
    pid = int(marker.read_text())
    deadline = time.monotonic() + 5
    while psutil.pid_exists(pid) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert not psutil.pid_exists(pid)


async def test_handler_serves_acp_rows_and_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent._fork import patches

    patches.install()
    monkeypatch.setenv("FAKE_ACP_MODE", "models")
    host = _make_host_process()
    ok = await host._handle_model_options(
        HostModelOptionsFrame(request_id="r1", harness="acp:fake")
    )
    assert ok.status == "ok"
    assert ok.routable_models == ["fast", "deep"]
    monkeypatch.setenv("FAKE_ACP_MODE", "none")
    missing = await host._handle_model_options(
        HostModelOptionsFrame(request_id="r2", harness="acp:missing")
    )
    assert missing.status == "failed"
    assert "unsupported" in (missing.error or "")
    _cleanup_host(host)


def test_listing_copilot_models_needs_no_policy_and_no_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    config = AcpAgentConfig(command="copilot --acp")
    for features in ("acp_policy_all_tools", ""):
        monkeypatch.setenv("OMNIGENT_FEATURES", features)
        env = acp_models._probe_executor_class()(config)._build_spawn_env()
        assert env["COPILOT_HOME"] == str(tmp_path)
        assert acp_copilot_policy_hook.ASK_ALL_ENV not in env

    other = acp_models._probe_executor_class()(AcpAgentConfig(command="other-agent --acp"))
    assert "COPILOT_HOME" not in other._build_spawn_env()
