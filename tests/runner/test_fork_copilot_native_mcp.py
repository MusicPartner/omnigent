"""``/mcp`` of a chat in Copilot's terminal: the saved choices, and Copilot's own commands."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from omnigent._fork import copilot_native_mcp as native_mcp
from omnigent._fork import patches

patches.install()

_LIVE = "/v1/sessions/conv_live/live-mcp-servers"


class _Terminal:
    """Stands in for Copilot in its terminal: records what is typed and saves the choice."""

    def __init__(self, home: Path) -> None:
        self.settings = home / "settings.json"
        self.settings.write_text(json.dumps({"theme": "dark", "disabledMcpServers": ["search"]}))
        self.typed: list[str] = []
        self.alive = self.idle = self.admitted = self.saves = True
        self.error: Exception | None = None
        # What ``copilot mcp list`` answers; unreadable when it is empty.
        listed = {"type": "http", "url": "https://mcp.example.test", "sourcePlugin": "tools"}
        self.listing: dict[str, Any] = {"mcpServers": {"search": {"source": "plugin", **listed}}}
        self.listings = 0

    def list_servers(self, *_command: str) -> dict[str, Any]:
        self.listings += 1
        return self.listing

    async def is_alive(self) -> bool:
        return self.alive

    def off(self) -> list[str]:
        return json.loads(self.settings.read_text())["disabledMcpServers"]

    def type(self, _bridge_dir: Path, *, content: str, opens_turn: bool) -> None:
        assert not opens_turn
        if self.error:
            raise self.error
        self.typed.append(content)
        _mcp, action, name = content.split(" ", 2)
        if self.saves:
            off = {*self.off(), name} if action == "disable" else {*self.off()} - {name}
            self.settings.write_text(json.dumps({"disabledMcpServers": sorted(off)}))


@pytest.fixture
def terminal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Terminal:
    from omnigent.harnesses.copilot_native import bridge

    terminal = _Terminal(tmp_path)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    monkeypatch.setattr(bridge, "inject_user_message", terminal.type)
    monkeypatch.setattr(native_mcp, "_is_idle", lambda _session: terminal.idle)
    monkeypatch.setattr(native_mcp, "_SAVED_WITHIN_S", 0.05)
    monkeypatch.setattr(native_mcp, "_LOOK_S", 0.01)
    monkeypatch.setattr("omnigent._fork.copilot_inventory._run_listing", terminal.list_servers)
    monkeypatch.setattr("omnigent._fork.copilot_assets.disabled_copilot_servers", lambda: ["wiki"])
    return terminal


@pytest.fixture
async def call(terminal: _Terminal) -> AsyncIterator[Callable[..., Any]]:
    from omnigent.runner import app as runner_app
    from omnigent.runner.claude_native_mcp_controls import ClaudeNativeMcpControls

    @asynccontextmanager
    async def admit_input(_session_id: str) -> AsyncIterator[bool]:
        yield terminal.admitted

    app = FastAPI()
    controls = ClaudeNativeMcpControls(
        session_harness_name=lambda _session: "copilot-native",
        native_pane_status={},
        resource_registry=SimpleNamespace(  # type: ignore[arg-type]
            terminal_registry=SimpleNamespace(get=lambda *_key: terminal),
            session_activity_epoch=lambda _session: 0,
            session_turn_is_active=lambda _session: False,
        ),
        server_client=None,  # type: ignore[arg-type]
        admit_input=admit_input,
    )
    runner_app.register_live_mcp_routes(app, process_manager=None, claude_native=controls)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://runner") as client:

        async def call(action: str = "", **body: object) -> tuple[int, dict[str, Any]]:
            response = await (
                client.post(f"{_LIVE}/{action}", json=body) if action else client.get(_LIVE)
            )
            return response.status_code, response.json()

        yield call


def _shown(**servers: str) -> dict[str, Any]:
    names = {name.replace("__", ":"): status for name, status in servers.items()}
    listed = [{"name": name, "status": status} for name, status in sorted(names.items())]
    return {"running": True, "partial": True, "can_toggle": True, "servers": listed}


async def test_the_panel_lists_and_switches_the_servers_that_copilot_saved_as_off(
    terminal: _Terminal, call: Callable[..., Any]
) -> None:
    # Settings lists a plugin's server under its plugin; Copilot knows only the server's name.
    assert await call() == (200, _shown(plugin__tools__search="disabled"))

    assert await call("enabled", name="docs", enabled=False) == (
        200,
        _shown(docs="disabled", plugin__tools__search="disabled"),
    )
    assert await call("enabled", name="plugin:tools:search", enabled=True) == (
        200,
        _shown(docs="disabled", plugin__tools__search="enabled"),
    )
    # It is on already.
    status, _ = await call("enabled", name="plugin:tools:search", enabled=True)
    assert status == 200
    assert terminal.typed == ["/mcp disable docs", "/mcp enable search"]


async def test_copilot_lists_its_servers_again_after_a_failure_or_for_another_server(
    terminal: _Terminal, call: Callable[..., Any]
) -> None:
    listing, terminal.listing = terminal.listing, {}
    assert await call() == (200, _shown(search="disabled"))
    terminal.listing = listing
    assert await call() == (200, _shown(plugin__tools__search="disabled"))

    listing["mcpServers"]["later"] = listing["mcpServers"]["search"]
    terminal.settings.write_text(json.dumps({"disabledMcpServers": ["search", "later"]}))
    both = _shown(plugin__tools__later="disabled", plugin__tools__search="disabled")
    for _ in range(2):
        assert await call() == (200, both)
    assert terminal.listings == 3


@pytest.mark.parametrize(
    ("terminal_is", "name", "enabled", "status", "error"),
    [
        ({"alive": False}, "docs", False, 409, "harness_not_running"),
        ({"idle": False}, "docs", False, 409, "harness_busy"),
        ({"admitted": False}, "docs", False, 409, "harness_busy"),
        ({"error": RuntimeError("no pane")}, "docs", False, 503, "mcp_disable_failed"),
        ({}, "docs\n/permissions allow-all", False, 400, "invalid_request"),
        # Omnigent's own server carries the policies' tools.
        ({}, "Omnigent", False, 404, "mcp_server_unknown"),
        ({}, "wiki", True, 502, "mcp_enable_refused"),
    ],
)
async def test_nothing_is_typed_where_the_choice_cannot_be_made(
    terminal: _Terminal,
    call: Callable[..., Any],
    terminal_is: dict[str, Any],
    name: str,
    enabled: bool,
    status: int,
    error: str,
) -> None:
    vars(terminal).update(terminal_is)

    answer = await call("enabled", name=name, enabled=enabled)

    assert (answer[0], answer[1]["error"]) == (status, error)
    assert terminal.typed == []


async def test_a_command_that_copilot_did_not_save_is_no_success(
    terminal: _Terminal, call: Callable[..., Any]
) -> None:
    terminal.saves = False
    answer = await call("enabled", name="docs", enabled=False)
    assert answer == (504, {"error": "mcp_disable_timeout"})


async def test_a_reconnect_says_why_the_terminal_cannot(
    terminal: _Terminal, call: Callable[..., Any]
) -> None:
    status, answer = await call("reconnect", name="docs")
    assert status == 200
    assert "/mcp reload" in answer["reconnect_error"]
    assert terminal.typed == []

    terminal.alive = False
    assert await call("reconnect", name="docs") == (409, {"error": "harness_not_running"})
    assert await call() == (200, {"running": False, "servers": []})


async def test_unreadable_choices_are_not_shown_as_all_on(
    terminal: _Terminal, call: Callable[..., Any]
) -> None:
    terminal.settings.write_text("{")
    assert await call() == (200, {"running": True, "servers": [], "status_unavailable": True})


def test_another_terminal_keeps_its_own_controls() -> None:
    claude = SimpleNamespace(
        _session_harness_name=lambda _session: "claude-native", handles=lambda _session: True
    )
    controls = native_mcp._Controls(claude)  # type: ignore[arg-type]
    assert not controls._is_copilot("conv_live")
    assert controls.handles("conv_live")
