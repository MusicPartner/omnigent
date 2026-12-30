"""Copilot in Settings: skill contents, the MCP switches in all three forms, and tool lists."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from omnigent import mcp_disabled_servers
from omnigent._fork import copilot_assets, copilot_inventory
from omnigent.errors import OmnigentError
from omnigent.harness_plugins import valid_harnesses
from omnigent.host import mcp_tools
from omnigent.host.frames import (
    CAP_MCP_SERVER_ENABLED,
    CAP_MCP_TOOLS,
    CAP_SKILL_CONTENT,
    HostSetMcpServerEnabledFrame,
)
from omnigent.inner import acp_executor
from omnigent.mcp_disabled_servers import (
    FILENAME,
    HARNESS_EXECUTORS,
    ServerKey,
    read_disabled_servers,
    set_disabled,
)
from omnigent.server.feature_flags import Feature, FeatureFlags, active_harnesses
from omnigent.server.host_registry import HostRegistry
from omnigent.server.routes import mcp_tools as tools_routes_module
from omnigent.server.routes.mcp_servers import create_mcp_servers_router
from omnigent.stores.host_store import HostStore

# Imported here, not in the test: the SDK 2 surface for this fake is added at test setup.
from tests._helpers.windows_reparse_points import link_directory
from tests.inner.test_copilot_executor import _ev, _install_fake_copilot, _user
from tests.server.helpers import sent_to_host
from tests.server.routes import test_mcp_tools as tools_route
from tests.server.routes import test_skill_content as content_route
from tests.server.routes.test_mcp_tools import tools_app  # noqa: F401
from tests.server.routes.test_skill_content import content_app  # noqa: F401
from tests.server.routes.test_skills import presession_app, skills_app  # noqa: F401
from tests.test_fork_copilot_inventory import EXECUTABLE, _listed, _write, cli  # noqa: F401

_ACTIVE_ENV = "OMNIGENT_RUNNER_MCP_DISABLED_SERVERS_ACTIVE_HARNESSES"
_SERVERS = {
    "mcpServers": {
        "tickets": {
            "type": "http",
            "url": "https://mcp.example.test/mcp",
            "headers": {"Authorization": "Bearer example-header-secret"},
            "source": "user",
        },
        "bundled": {
            "command": "tool",
            "args": ["${CLAUDE_PLUGIN_ROOT}/server.js"],
            "env": {"CLAUDE_PLUGIN_ROOT": "plugin-folder", "KEY": "example-env-secret"},
            "cwd": "${CLAUDE_PLUGIN_ROOT}/run",
            "source": "plugin",
            "sourcePlugin": "toolkit",
        },
        "notes": {"type": "local", "command": "tool", "cwd": "work", "source": "user"},
        "company": {"command": "tool", "source": "managed"},
        "Omnigent": {"command": "tool", "source": "user"},
    }
}


@pytest.fixture(autouse=True)
def copilot_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "copilot-home"
    monkeypatch.setenv("COPILOT_HOME", str(home))
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path / "omnigent-config"))
    monkeypatch.delenv(_ACTIVE_ENV, raising=False)
    for module in (copilot_inventory, copilot_assets):
        monkeypatch.setattr(module, "copilot_cli_executable", lambda: EXECUTABLE)
    return home


def _skill_text(name: str, body: str) -> str:
    return f"---\nname: {name}\ndescription: What it does\n---\n{body}\n"


def _listings(tmp_path: Path, copilot_home: Path) -> dict[tuple[str, ...], Any]:
    """Skills and a plugin on disk, with the listings the CLI gives for them."""
    own = tmp_path / "skills" / "own-folder"
    _write(own / "SKILL.md", _skill_text("own-label", "Personal body."))
    named = tmp_path / "skills" / "by-file"
    _write(named / "SKILL.md", _skill_text("by-file", "Listed by its file."))
    commands = tmp_path / "plugin-commands"
    _write(commands / "greet.md", "Say hello.\n")
    plugin = copilot_home / "installed-plugins" / "market" / "kit"
    _write(plugin / "skills" / "review" / "SKILL.md", _skill_text("review", "Plugin body."))
    skills = [
        {"name": name, "source": source, "path": str(path), "enabled": enabled}
        for name, source, path, enabled in (
            ("own-label", "personal-copilot", own, True),
            ("by-file", "personal-agents", named / "SKILL.md", True),
            ("greet", "plugin", commands, True),
            ("off", "personal-copilot", own, False),
        )
    ]
    return {
        ("skill", "list"): (0, json.dumps(skills)),
        ("plugin", "list"): (0, json.dumps([_listed("kit", "market")])),
    }


def _plugin_skill_id() -> str:
    [row] = copilot_inventory.copilot_plugin_rows(EXECUTABLE)
    entries: Any = row["skill_entries"]
    return entries[0]["id"]


@pytest.mark.parametrize(
    ("harness", "name", "from_plugin", "content"),
    [
        ("copilot-native", "own-label", False, "Personal body."),
        ("acp:copilot-cli", "by-file", False, "Listed by its file."),
        ("copilot", "greet", False, "Say hello."),
        ("copilot-native", "kit:review", True, "Plugin body."),
        # Only a listed, enabled skill opens, and nothing in the request is read as a path.
        ("copilot-native", "off", False, None),
        ("copilot-native", "unlisted", False, None),
        ("copilot-native", "../own-folder", False, None),
    ],
    ids=["folder", "file-path", "command", "plugin", "disabled", "unlisted", "path"],
)
async def test_a_listed_copilot_skill_opens(
    content_app,  # noqa: F811
    cli,  # noqa: F811
    tmp_path: Path,
    copilot_home: Path,
    harness: str,
    name: str,
    from_plugin: bool,
    content: str | None,
) -> None:
    from tests.host.test_connect import _make_host_process

    cli(_listings(tmp_path, copilot_home))
    source_id = _plugin_skill_id() if from_plugin else None
    host = _make_host_process()
    app, registry, _ = content_app
    conn = content_route._register(registry, CAP_SKILL_CONTENT, copilot_assets.CAP_COPILOT_ASSETS)
    url = (
        f"/v1/hosts/{content_route._HOST_ID}/harnesses/{harness}/skills/{name.replace('/', '%2F')}"
    )

    async with content_route._client(app) as client:
        task = asyncio.create_task(
            client.get(
                url,
                params={"source_id": source_id} if source_id else None,
                headers={"x-test-user": "owner"},
            )
        )
        frame = await sent_to_host(conn, task)
        conn.pending_skill_content[frame.request_id].set_result(host._handle_skill_content(frame))
        response = await task

    if content is None:
        assert response.status_code == 502
        return
    assert response.status_code == 200, response.text
    assert (response.json()["name"], response.json()["content"].strip()) == (name, content)


@pytest.mark.parametrize("harness", ["copilot-native", "copilot", "acp:copilot-cli"])
async def test_the_skills_list_of_every_copilot_form_is_what_copilot_loads(
    presession_app,  # noqa: F811
    cli,  # noqa: F811
    tmp_path: Path,
    copilot_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    harness: str,
) -> None:
    """Settings asks for the person's home; the skills of Claude Code there are not Copilot's."""
    from tests.host.test_connect import _make_host_process

    cli(_listings(tmp_path, copilot_home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    _write(tmp_path / ".claude/skills/claudes/SKILL.md", _skill_text("claudes", "Not Copilot's."))
    app, _, conn, *_ = presession_app

    async with content_route._client(app) as client:
        task = asyncio.create_task(
            client.get(
                "/v1/skills",
                params={"host_id": conn.host_id, "harness": harness, "path": str(tmp_path)},
                headers={"x-test-user": "owner"},
            )
        )
        frame = await sent_to_host(conn, task)
        conn.pending_skills[frame.request_id].set_result(
            _make_host_process()._handle_skills(frame)
        )
        response = await task

    assert response.status_code == 200, response.text
    names = [skill["name"] for skill in response.json()["skills"]]
    assert names == ["own-label", "by-file", "greet"]


@pytest.mark.parametrize("linked", ["SKILL.md", "command"])
def test_a_copilot_skill_that_links_out_of_its_folder_is_not_read(
    tmp_path: Path, linked: str
) -> None:
    outside = tmp_path / "outside.md"
    _write(outside, _skill_text("skill", "Not a skill's text."))
    folder = tmp_path / "skill"
    folder.mkdir()
    link = folder / ("SKILL.md" if linked == "SKILL.md" else "skill.md")
    try:
        os.symlink(outside, link)
    except OSError:
        pytest.skip("this account cannot create a symbolic link")

    assert copilot_assets._skill_in(folder, "skill") is None


def test_a_junction_out_of_a_copilot_skills_folder_is_not_read(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    _write(outside / "SKILL.md", _skill_text("skill", "Not a skill's text."))
    folder = tmp_path / "skill"
    folder.mkdir()
    links = [folder / "linked", folder / "skill.md"]
    for link in links:
        link_directory(link, outside)
    try:
        assert copilot_assets._skill_in(folder, "skill") is None
        assert not copilot_assets._inside(folder / "linked" / "SKILL.md", folder)
    finally:
        for link in links:
            link.rmdir() if os.name == "nt" else link.unlink()
    assert (outside / "SKILL.md").is_file()


@pytest.mark.parametrize(
    ("app_fixture", "route", "capability", "detail"),
    [
        ("content_app", "skill", CAP_SKILL_CONTENT, "update the host to see skill contents"),
        ("tools_app", "tools", CAP_MCP_TOOLS, "update the host to list MCP tools"),
    ],
)
async def test_a_host_without_copilot_contents_is_asked_to_update(
    request: pytest.FixtureRequest,
    app_fixture: str,
    route: str,
    capability: str,
    detail: str,
) -> None:
    app, registry, _ = request.getfixturevalue(app_fixture)
    conn = content_route._register(registry, capability)
    host_url = f"/v1/hosts/{content_route._HOST_ID}"
    headers = {"x-test-user": "owner"}

    async with content_route._client(app) as client:
        if route == "skill":
            url = f"{host_url}/harnesses/copilot-native/skills/review"
            response = await client.get(url, headers=headers)
        else:
            body = {"harness": "copilot", "server": "tickets"}
            response = await client.post(tools_route._URL, json=body, headers=headers)

    assert (response.status_code, response.json()["detail"]) == (501, detail)
    assert conn.outbound_queue.empty()


@pytest.mark.parametrize(
    ("server", "plugin"),
    [("tickets", None), ("bundled", "toolkit")],
    ids=["own", "from-a-plugin"],
)
async def test_the_copilot_switch_is_stored_and_shown(
    db_uri: str,
    cli,  # noqa: F811
    server: str,
    plugin: str | None,
) -> None:
    from tests.host.test_connect import _make_host_process

    cli({("mcp", "list"): (0, json.dumps(_SERVERS))})
    host = _make_host_process()
    registry = HostRegistry()
    hosts = HostStore(db_uri)
    hosts.upsert_on_connect(content_route._HOST_ID, "laptop", "owner")
    app = FastAPI()
    app.include_router(
        create_mcp_servers_router(
            registry,
            hosts,
            auth_provider=content_route._Auth(),
            mcp_disabled_servers=True,
            feature_flags=FeatureFlags(frozenset({Feature.MCP_DISABLED_SERVERS})),
        ),
        prefix="/v1",
    )

    @app.exception_handler(OmnigentError)
    async def handle_error(request: Request, exc: OmnigentError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content={"detail": exc.message})

    conn = content_route._register(registry, CAP_MCP_SERVER_ENABLED)
    # The browser also sends the id of a plugin's server, which the listing does not have.
    source_id = "a" * 64 if plugin else None
    body = {"harness": "copilot", "server": server, "plugin": plugin, "enabled": False}
    body["source_id"] = source_id
    url = f"/v1/hosts/{content_route._HOST_ID}/mcp-servers/enabled"

    async with content_route._client(app) as client:
        task = asyncio.create_task(client.put(url, json=body, headers={"x-test-user": "owner"}))
        frame = await sent_to_host(conn, task)
        result = await asyncio.to_thread(host._handle_set_mcp_server_enabled, frame)
        conn.pending_mcp_server_enabled[frame.request_id].set_result(result)
        response = await task

    assert response.status_code == 200, response.text
    assert response.json()["server"]["enabled"] is False
    assert [(key.server, key.plugin) for key in read_disabled_servers()] == [(server, None)]
    assert _shown(host) == {
        name: (str(name != server).lower(), str(name == "company").lower())
        for name in ("tickets", "bundled", "notes", "company")
    }


def _shown(host: Any) -> dict[str, tuple[str | None, str | None]]:
    """Copilot's rows in Settings: whether each switch is on, and whether it is locked."""
    rows = host._mcp_inventory.discover("copilot")
    return {
        row["name"]: (row.get("enabled"), row.get("locked"))
        for row in rows
        if row["harness"] == "copilot"
    }


@pytest.mark.parametrize(
    ("server", "error"),
    [
        ("company", "Managed MCP servers cannot be toggled"),
        # The CLI compares names without case, so this would turn Omnigent's own server off.
        ("Omnigent", "MCP server no longer exists or its source changed; refresh inventory"),
    ],
)
def test_the_host_refuses_a_copilot_switch(
    cli,  # noqa: F811
    server: str,
    error: str,
) -> None:
    from tests.host.test_connect import _make_host_process

    cli({("mcp", "list"): (0, json.dumps(_SERVERS))})
    frame = HostSetMcpServerEnabledFrame(
        request_id="switch", harness="copilot", server=server, enabled=False
    )

    result = _make_host_process()._handle_set_mcp_server_enabled(frame)

    assert (result.status, result.error, result.error_code) == ("failed", error, "invalid_server")
    assert not read_disabled_servers()


def test_a_copilot_switch_answers_when_the_servers_cannot_be_listed(cli) -> None:  # noqa: F811
    from tests.host.test_connect import _make_host_process

    cli({("mcp", "list"): (1, "")})
    frame = HostSetMcpServerEnabledFrame(
        request_id="switch", harness="copilot", server="tickets", enabled=False
    )

    result = _make_host_process()._handle_set_mcp_server_enabled(frame)

    assert (result.status, result.error_code) == ("failed", "io")
    assert result.error == "`copilot mcp list` exited 1"


def test_a_copilot_switch_shows_what_a_launch_does_after_a_plugin_is_gone(
    cli,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person's own server has the name of one that a removed plugin brought."""
    from tests.host.test_connect import _make_host_process

    cli({("mcp", "list"): (0, json.dumps(_SERVERS))})
    monkeypatch.setenv(_ACTIVE_ENV, '["copilot"]')
    left = [
        {"harness": "copilot", "server": "tickets", "plugin": "removed"},
        {"harness": "copilot", "server": "OMNIGENT"},
    ]
    _write(tmp_path / "omnigent-config" / FILENAME, {"version": 1, "disabled": left})
    host = _make_host_process()

    assert copilot_assets.disabled_copilot_servers() == ["tickets"]
    assert _shown(host)["tickets"] == ("false", "false")

    frame = HostSetMcpServerEnabledFrame(
        request_id="switch", harness="copilot", server="tickets", enabled=True
    )
    assert host._handle_set_mcp_server_enabled(frame).status == "ok"
    assert copilot_assets.disabled_copilot_servers() == []
    assert _shown(host)["tickets"] == ("true", "false")


@pytest.mark.parametrize(
    ("server", "plugin", "sent", "folder"),
    [
        ("tickets", None, "Bearer example-header-secret", ""),
        ("bundled", "toolkit", "plugin-folder/server.js", "plugin-folder/run"),
        ("notes", None, '"transport": "stdio"', "work"),
        ("company", None, '"transport": "stdio"', ""),
    ],
    ids=["http-with-header", "plugin-stdio", "local-type", "managed"],
)
async def test_a_copilot_server_is_probed_like_the_others(
    tools_app,  # noqa: F811
    cli,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    server: str,
    plugin: str | None,
    sent: str,
    folder: str,
) -> None:
    from tests.host.test_connect import _make_host_process

    cli({("mcp", "list"): (0, json.dumps(_SERVERS))})
    payloads: list[str] = []

    async def probe_worker(payload: str) -> dict[str, object]:
        payloads.append(payload)
        tools = [{"name": "search", "description": None}]
        return {"tools": tools, "connection": "connected", "truncated": False}

    monkeypatch.setattr(mcp_tools, "_probe_worker", probe_worker)
    host = _make_host_process()
    app, registry, _ = tools_app
    conn = tools_route._register(registry, CAP_MCP_TOOLS, copilot_assets.CAP_COPILOT_ASSETS)
    body = {"harness": "copilot", "server": server, "plugin": plugin, "source_id": "a" * 64}

    async with tools_route._client(app) as client:
        task = asyncio.create_task(
            client.post(tools_route._URL, json=body, headers={"x-test-user": "owner"})
        )
        frame = await sent_to_host(conn, task)
        conn.pending_mcp_tools[frame.request_id].set_result(await host._handle_mcp_tools(frame))
        response = await task

    assert response.status_code == 200, response.text
    assert [tool["name"] for tool in response.json()["tools"]] == ["search"]
    # The secret goes to the probe on the host and never to the server.
    assert sent in payloads[0].replace("\\\\", "/")
    assert Path(json.loads(payloads[0])["cwd"]) == Path.home() / folder
    assert "example-" not in response.text


async def test_copilot_probes_share_a_listing_and_end_before_the_server_stops_waiting(
    cli,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def probe_worker(_payload: str) -> dict[str, object]:
        return {"tools": [], "connection": "connected", "truncated": False}

    monkeypatch.setattr(mcp_tools, "_probe_worker", probe_worker)
    fake = cli({("mcp", "list"): (0, json.dumps(_SERVERS))})
    tools = mcp_tools.HostMcpTools()
    for name in ("tickets", "notes"):
        assert (await tools.probe("copilot", name))["connection"] == "connected"
    assert len(fake.calls) == 1
    # A name the last list does not have can be new.
    with pytest.raises(LookupError):
        await tools.probe("copilot", "new")
    assert len(fake.calls) == 2

    async def slow_worker(_payload: str) -> dict[str, object]:
        await asyncio.sleep(30)
        raise AssertionError("not stopped")

    monkeypatch.setattr(mcp_tools, "_probe_worker", slow_worker)
    assert copilot_assets.PROBE_WITH_LISTING_S + 1 < tools_routes_module._MCP_TOOLS_TIMEOUT_S
    monkeypatch.setattr(copilot_assets, "PROBE_WITH_LISTING_S", 0.05)
    assert (await tools.probe("copilot", "company"))["connection"] == "timeout"


async def _terminal_session_args(
    monkeypatch: pytest.MonkeyPatch, session_id: str | None = None
) -> list[str]:
    from omnigent.runtime import launch_contributions
    from omnigent.runtime.launch_contributions import LaunchRequest, LaunchStage

    request = LaunchRequest(
        LaunchStage.NATIVE_SESSION, "copilot-native", "copilot-native", session_id, {}, args=()
    )
    return list(launch_contributions.compose_native(request).args)


async def _acp_session_args(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    started = AsyncMock(side_effect=OSError("not started in a test"))
    monkeypatch.setattr(acp_executor.asyncio, "create_subprocess_exec", started)
    monkeypatch.setattr(copilot_assets, "drives_copilot_cli", lambda _executor: True)
    executor = acp_executor.AcpExecutor(
        acp_executor.AcpAgentConfig(command="agent-program --acp", name="Copilot")
    )
    # A restarted process gets the same arguments, not a second set.
    for _start in range(2):
        with pytest.raises(OSError, match="not started"):
            await executor._start_process()
    return list(started.call_args.args[1:])


async def _sdk_session_args(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from omnigent.inner.copilot_executor import CopilotExecutor

    state = _install_fake_copilot(monkeypatch, [[_ev("ASSISTANT_MESSAGE", content="ok")]])
    executor = CopilotExecutor(github_token="fixture-token")
    _ = [event async for event in executor.run_turn([_user("hi")], [], "")]
    await executor.close()
    disabled = state["create_kwargs"][0].get("mcp", {}).get("disabled_servers", [])
    # The SDK takes names, not arguments; show them as the other forms do.
    return [arg for name in disabled for arg in ("--disable-mcp-server", name)]


def test_every_copilot_form_has_its_switches() -> None:
    forms = {harness for harness in valid_harnesses() if copilot_assets._is_copilot(harness)}
    assert set(HARNESS_EXECUTORS["copilot"]) == {*forms, "acp:copilot-cli"}


@pytest.mark.parametrize(
    "session_args",
    [_terminal_session_args, _acp_session_args, _sdk_session_args],
    ids=["terminal", "acp", "sdk"],
)
@pytest.mark.parametrize("active", [True, False], ids=["switches-on", "switches-off"])
async def test_a_server_turned_off_does_not_reach_a_copilot_session(
    monkeypatch: pytest.MonkeyPatch, session_args: Any, active: bool
) -> None:
    set_disabled(ServerKey("copilot", "tickets"), True)
    set_disabled(ServerKey("copilot", "bundled", "toolkit"), True)
    set_disabled(ServerKey("claude", "other"), True)
    monkeypatch.setenv(_ACTIVE_ENV, json.dumps(["claude", "copilot"] if active else ["claude"]))

    args = await session_args(monkeypatch)

    expected = ["--disable-mcp-server", "bundled", "--disable-mcp-server", "tickets"]
    assert [arg for arg in args if arg != "--acp"] == (expected if active else [])


def _person_inherits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mcp: dict[str, Any]) -> None:
    _write(tmp_path / "omnigent-settings" / "config.yaml", {"mcp": mcp})
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path / "omnigent-settings"))


_EACH_FORM = pytest.mark.parametrize(
    "session_args",
    [_terminal_session_args, _acp_session_args, _sdk_session_args],
    ids=["terminal", "acp", "sdk"],
)


@_EACH_FORM
@pytest.mark.parametrize(
    ("mcp", "left_out"),
    [
        ({"inherit": False}, ["bundled", "company", "notes", "tickets"]),
        ({"inherit": False, "allow": ["notes", "company"]}, ["bundled", "tickets"]),
        ({"inherit": True, "allow": ["notes"]}, []),
    ],
    ids=["none", "some-allowed", "all"],
)
async def test_a_person_can_keep_every_server_out_that_they_did_not_allow(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    cli,  # noqa: F811
    session_args: Any,
    mcp: dict[str, Any],
    left_out: list[str],
) -> None:
    """As for Claude and Codex; Omnigent's own server stays, however its name is written."""
    cli({("mcp", "list"): (0, json.dumps(_SERVERS))})
    _person_inherits(tmp_path, monkeypatch, mcp)

    args = [arg for arg in await session_args(monkeypatch) if arg != "--acp"]

    assert args == [arg for name in left_out for arg in ("--disable-mcp-server", name)]


@_EACH_FORM
async def test_a_launch_is_refused_when_nobody_can_name_the_servers_to_keep_out(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    cli,  # noqa: F811
    session_args: Any,
) -> None:
    cli({("mcp", "list"): (1, "")})
    _person_inherits(tmp_path, monkeypatch, {"inherit": False})
    refusals: list[str] = []
    refusal = mcp_disabled_servers.McpStrictModeError

    class Noted(refusal):
        def __init__(self, *args: Any, **options: Any) -> None:
            super().__init__(*args, **options)
            refusals.append(str(self))

    monkeypatch.setattr(mcp_disabled_servers, "McpStrictModeError", Noted)
    # The SDK form makes it the turn's error, so no session is there to look at.
    with pytest.raises((Noted, AssertionError, IndexError)):
        await session_args(monkeypatch)
    assert refusals and "`copilot mcp list` exited 1" in refusals[0]
    assert "mcp.inherit: true" in refusals[0]


@pytest.mark.parametrize(
    ("listing", "off"),
    [
        ((0, json.dumps(_SERVERS)), ["tickets"]),
        # Nobody can tell which servers the organization manages, so none starts again.
        ((1, ""), ["Company", "tickets"]),
    ],
    ids=["listed", "listing-fails"],
)
async def test_a_launch_starts_a_managed_server_that_was_turned_off_before(
    monkeypatch: pytest.MonkeyPatch,
    cli,  # noqa: F811
    listing: tuple[int, str],
    off: list[str],
) -> None:
    """The switch is older than the company's rule; Copilot compares names without case."""
    fake = cli({("mcp", "list"): listing})
    monkeypatch.setenv(_ACTIVE_ENV, '["copilot"]')
    assert copilot_assets.disabled_copilot_servers() == []
    assert not fake.calls
    set_disabled(ServerKey("copilot", "Company"), True)
    set_disabled(ServerKey("copilot", "tickets"), True)

    assert copilot_assets.disabled_copilot_servers() == off


@pytest.mark.parametrize("listed", [False, True], ids=["listing-fails", "listed"])
@pytest.mark.parametrize(
    ("harness", "session_args"),
    [
        ("copilot-native", _terminal_session_args),
        ("acp", _acp_session_args),
        ("copilot", _sdk_session_args),
    ],
)
async def test_the_person_is_told_when_no_list_says_which_servers_are_managed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    cli,  # noqa: F811
    harness: str,
    session_args: Any,
    listed: bool,
) -> None:
    from omnigent._fork import copilot_native_launch, copilot_servers_note, launch_notes
    from omnigent.runtime.launch_contributions import worker_start_env

    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv(_ACTIVE_ENV, '["copilot"]')
    for server in ("Company", "tickets"):
        set_disabled(ServerKey("copilot", server), True)
    cli({("mcp", "list"): (0, json.dumps(_SERVERS)) if listed else (1, "")})
    notes: list[tuple[str, str, str]] = []

    async def post(_client: object, session: str, *, code: str, note: str, about: str) -> None:
        notes.append((session, code, about))
        assert about in note

    monkeypatch.setattr(launch_notes, "post_note", post)

    ready = copilot_servers_note._after_a_workers_turn(AsyncMock(return_value=None), None)

    async def turn() -> None:
        if harness == "copilot-native":
            for step in copilot_native_launch._preparations:
                if step.__module__.endswith("copilot_servers_note"):
                    await step("s1", "client", None)
            await session_args(monkeypatch, "s1")
        else:
            await ready("s1", harness, "client", {})
            for name, value in (worker_start_env("s1", harness, {}, {}) or {}).items():
                monkeypatch.setenv(name, value)
            await session_args(monkeypatch)
        # A note before the answer would look like the outcome of the turn.
        assert notes == []

    # Each start that cannot read the list says it; the server keeps the first note.
    for _ in range(2):
        await asyncio.create_task(turn())
        if held := launch_notes._held.pop("s1", None):
            for send in held.posts.values():
                await send()
        for _step in range(5):
            await asyncio.sleep(0)
        told = [("s1", "copilot_mcp_servers_unread", "Company, tickets")]
        assert notes == ([] if listed else told)
        notes.clear()


@pytest.mark.parametrize(
    ("enabled", "flags", "harnesses"),
    [
        (True, {Feature.MCP_DISABLED_SERVERS}, ["copilot"]),
        (True, {Feature.MCP_DISABLED_SERVERS_CLAUDE}, ["claude"]),
        (False, {Feature.MCP_DISABLED_SERVERS}, []),
    ],
)
def test_the_copilot_switch_is_released_with_the_mcp_switches(
    enabled: bool, flags: set[Feature], harnesses: list[str]
) -> None:
    assert active_harnesses(enabled, FeatureFlags(frozenset(flags))) == harnesses
