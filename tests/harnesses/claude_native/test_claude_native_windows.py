"""Fork-owned Windows variants of Claude native wrapper tests.

On Windows the terminal launch env also carries ``PATH``, and the rebuilt
transcript JSON escapes the backslashes of attachment paths, so the upstream
assertions on those are skipped there and these variants run instead.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from omnigent.harnesses.claude_native import main as claude_native
from omnigent.inner.native_attachments import attachment_cache_dir
from tests.harnesses.claude_native.test_claude_native import (  # noqa: F401
    _isolate_provider_defaults,
    _load_invocation_settings,
    _test_bridge_dir,
)


def test_claude_terminal_request_pins_launch_cwd(tmp_path, monkeypatch) -> None:
    """
    The terminal launch body pins ``cwd`` to the user's launch dir.

    Regression for the interaction where the wrapper runs on the same
    host as the runner subprocess, so ``Path.cwd()`` here equals the
    runner's ``RUNNER_WORKSPACE`` env. If the wrapper omits ``cwd`` /
    sends the placeholder ``"."``, the runner falls through to
    ``compute_default_env_root`` which (under
    ``per_session_workspace=True``) returns
    ``<workspace>/<conversation_id>`` -- a directory the runner never
    creates. tmux then silently launches in ``$HOME``.

    Test also guards: ``bridge_inject_dir`` stays a boolean opt-in
    (sending the path string would resurrect a directory-traversal
    vector the runner now ignores) and the experimental Claude
    Channels flag is not snuck in.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("API_TIMEOUT_MS", raising=False)
    bridge_dir = _test_bridge_dir(tmp_path, monkeypatch)
    body = claude_native._claude_terminal_request(
        ("--resume", "claude-session", "-p", "hi"),
        command="claude",
        bridge_dir=bridge_dir,
    )

    assert body["terminal"] == "claude"
    assert body["session_key"] == "main"
    # Boolean opt-in only — sending the path string would resurrect the
    # directory-traversal vector the runner now ignores.
    assert body["bridge_inject_dir"] is True
    spec = body["spec"]
    assert spec["command"] == "claude"
    assert {key: value for key, value in spec["env"].items() if key != "PATH"} == {
        "CLAUDE_AGENT_SDK_CLIENT_APP": "omnigent",
        "ENABLE_TOOL_SEARCH": "true",
        "CLAUDE_CODE_DISABLE_AGENT_VIEW": "1",
        "CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY": "1",
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_ENV_FILE": claude_native.claude_tool_env_file(),
        "API_TIMEOUT_MS": "120000",
    }
    assert spec["os_env_type"] == "caller_process"
    # Claude Code emits long interactive transcripts; this value is
    # the tmux history limit for the native terminal.
    assert spec["scrollback"] == 100000
    # The wrapper pins cwd explicitly to the launch directory; assert
    # the literal value, not just "some path is set", so a regression
    # back to a placeholder like ``"."`` is caught.
    assert spec["cwd"] == str(tmp_path.resolve())
    assert "log_file" not in spec

    args = spec["args"]
    assert args[:4] == ["--resume", "claude-session", "-p", "hi"]
    mcp_index = args.index("--mcp-config")
    mcp_config = json.loads(args[mcp_index + 1])
    assert mcp_config["mcpServers"]["omnigent"]["args"] == [
        "-I",
        "-m",
        "omnigent.harnesses.claude_native.bridge",
        "serve-mcp",
        "--bridge-dir",
        str(bridge_dir),
    ]
    # The experimental Claude Channels flag is blocked at the org
    # policy layer — the wrapper must not pass it. Web-UI input now
    # goes through tmux send-keys.
    assert "--dangerously-load-development-channels" not in args
    settings = _load_invocation_settings(args)
    assert sorted(settings["hooks"]) == [
        "MessageDisplay",
        "PostToolUse",
        "PreCompact",
        "SessionEnd",
        "SessionStart",
        "Stop",
        "StopFailure",
        "TaskCompleted",
        "TaskCreated",
        "UserPromptSubmit",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("resume_path", ["legacy", "runner", "cli"])
async def test_resume_restores_attachments_using_the_launch_bridge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    resume_path: str,
) -> None:
    """A cold transcript rebuild downloads ZIP files into the attachment cache."""
    from omnigent.harnesses.claude_native import bridge as claude_native_bridge
    from omnigent.harnesses.claude_native.bridge import _CONFIG_FILE

    projects = tmp_path / "projects"
    monkeypatch.setattr(claude_native, "_CLAUDE_PROJECTS_DIR", projects)
    legacy_bridge = tmp_path / "legacy-bridge"
    bridge_dir = legacy_bridge if resume_path == "legacy" else tmp_path / "live-bridge"
    monkeypatch.setattr(
        claude_native_bridge, "bridge_dir_for_conversation_id", lambda _conv: legacy_bridge
    )

    def live_bridge(bridge_id: str) -> Path:
        assert bridge_id == "rotated-bridge-id"
        return bridge_dir

    monkeypatch.setattr(claude_native, "bridge_dir_for_bridge_id", live_bridge)
    workspace = tmp_path / "replacement-repo"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    zip_bytes = b"PK\x03\x04 resumed zip"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/sessions/conv_abc":
            return httpx.Response(
                200,
                json={
                    "external_session_id": "sid123",
                    "labels": {
                        "omnigent.wrapper": "claude-code-native-ui",
                        claude_native.BRIDGE_ID_LABEL_KEY: "rotated-bridge-id",
                    },
                },
            )
        if path.endswith("/resources/files/file_zip/content"):
            return httpx.Response(200, content=zip_bytes)
        if path.endswith("/resources/files/file_zip"):
            return httpx.Response(
                200,
                json={
                    "id": "file_zip",
                    "name": "bundle.zip",
                    "content_type": "application/zip",
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "type": "message",
                        "role": "user",
                        "content": [
                            {
                                "type": "input_file",
                                "file_id": "file_zip",
                                "filename": "bundle.zip",
                            },
                            {"type": "input_text", "text": "unpack this"},
                        ],
                    }
                ],
                "has_more": False,
            },
        )

    transport = httpx.MockTransport(handler)
    expected = attachment_cache_dir(bridge_dir) / "bundle.zip"
    async with httpx.AsyncClient(transport=transport, base_url="https://example.com") as client:
        for attempt in range(2):
            if resume_path == "cli":
                args = await claude_native._resolve_cold_resume_args(client, "conv_abc")
                assert args == ("--resume", "sid123")
                written = claude_native._claude_project_dir_for_cwd(workspace) / "sid123.jsonl"
            else:
                written = await claude_native._ensure_local_claude_resume_transcript(
                    client,
                    session_id="conv_abc",
                    external_session_id="sid123",
                    workspace=workspace,
                    bridge_dir=bridge_dir if resume_path == "runner" else None,
                )
            assert expected.read_bytes() == zip_bytes
            assert list(workspace.iterdir()) == []
            if attempt == 0:
                expected.unlink()

    assert not (bridge_dir / _CONFIG_FILE).exists()
    expected = attachment_cache_dir(bridge_dir) / "bundle.zip"
    assert expected.read_bytes() == zip_bytes
    assert written is not None
    records = [json.loads(line) for line in written.read_text(encoding="utf-8").splitlines()]
    user_content = records[0]["message"]["content"]
    texts = (
        [user_content]
        if isinstance(user_content, str)
        else [block["text"] for block in user_content]
    )
    assert any(f"[Attached: {expected}]" in text for text in texts)

    if resume_path != "legacy":
        assert not attachment_cache_dir(legacy_bridge).exists()
