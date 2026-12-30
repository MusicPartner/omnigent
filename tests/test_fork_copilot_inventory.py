"""Copilot CLI inventory family: real ``list --json`` shapes, bounded listings and host wiring."""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import copilot_assets
from omnigent._fork import copilot_inventory as inventory
from omnigent._fork import harness_startup_copilot as copilot_startup
from omnigent.host import frames, mcp_inventory
from omnigent.host import skills as host_skills
from omnigent.inner import _proc
from omnigent.spec.skill_sources import SkillSourceContext
from omnigent.spec.types import SkillSpec
from tests.server.routes import test_plugins as plugin_route
from tests.server.routes.test_plugins import plugins_app  # noqa: F401

FIXTURES = Path(__file__).parent / "_fixtures" / "copilot_cli"
EXECUTABLE = "copilot.cmd"
SECRET_VALUES = (
    "example-query-secret",
    "example-header-secret",
    "example-env-secret",
    "/home/example",
)
HANG = object()


@pytest.fixture(autouse=True)
def _no_agent_files_of_this_computer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))


def _fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeProcess:
    """Stands in for ``subprocess.Popen``: it finishes with a return code and stdout, or hangs
    until the listing kills its process tree."""

    pid = 4242
    args = "copilot"

    def __init__(self, return_code: int, stdout: str, *, hangs: bool) -> None:
        self.returncode: int | None = return_code
        self.stdout = stdout
        self.hangs = hangs
        self.killed = False

    def __enter__(self) -> FakeProcess:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def poll(self) -> int | None:
        return self.returncode

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        if self.hangs and not self.killed:
            raise subprocess.TimeoutExpired("copilot", timeout or 0)
        return self.stdout, ""


class FakeCli:
    """Stand-in for ``subprocess.Popen`` keyed by the listing's arguments.

    Each value is ``(return code, stdout)``, :data:`HANG`, or an exception to raise.
    """

    def __init__(self, outputs: dict[tuple[str, ...], Any]) -> None:
        self.outputs = outputs
        self.calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []
        self.processes: list[FakeProcess] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> FakeProcess:
        key = tuple(argv[1:-1])
        self.calls.append((key, kwargs))
        outcome = self.outputs[key]
        if isinstance(outcome, BaseException):
            raise outcome
        process = (
            FakeProcess(0, "", hangs=True)
            if outcome is HANG
            else FakeProcess(outcome[0], outcome[1], hangs=False)
        )
        self.processes.append(process)
        return process


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[tuple[str, ...], Any]], FakeCli]:
    """Install a :class:`FakeCli` as the process starter; kills are recorded, not sent."""

    def install(outputs: dict[tuple[str, ...], Any]) -> FakeCli:
        fake = FakeCli(outputs)
        monkeypatch.setattr(subprocess, "Popen", fake)

        def kill_tree(process: FakeProcess) -> None:
            process.killed = True

        monkeypatch.setattr(_proc, "kill_tree", kill_tree)
        return fake

    return install


def _healthy_outputs() -> dict[tuple[str, ...], Any]:
    return {
        ("mcp", "list"): (0, _fixture_text("mcp_list.json")),
        ("skill", "list"): (0, _fixture_text("skill_list.json")),
    }


def test_mcp_summaries_keep_user_servers_and_leave_out_secrets(cli) -> None:
    cli(_healthy_outputs())

    servers = inventory.copilot_mcp_servers(EXECUTABLE)

    by_name = {server.summary["name"]: server.summary for server in servers}
    assert set(by_name) == {"docs-http", "notes-stdio", "plugin-http"}
    assert by_name["docs-http"] == {
        "name": "docs-http",
        "harness": "copilot",
        "transport": "http",
        "scope": "user",
        "url_host": "mcp.example.test",
    }
    assert by_name["notes-stdio"]["transport"] == "stdio"
    assert by_name["plugin-http"]["plugin"] == "example-plugin"
    serialized = json.dumps([server.summary for server in servers])
    assert not [value for value in SECRET_VALUES if value in serialized]


def test_skills_keep_enabled_user_level_entries_only(cli) -> None:
    cli(_healthy_outputs())

    skills = inventory.copilot_skill_specs(EXECUTABLE, "all")

    assert [skill.name for skill in skills] == ["example-review", "example-inherited"]
    assert skills[0].description == "Reviews a change against the team checklist."
    assert all(skill.skill_dir is None and skill.user_invocable for skill in skills)


def test_skill_filter_names_only_the_listed_skills_and_none_skips_the_cli(cli) -> None:
    fake = cli(_healthy_outputs())

    assert [s.name for s in inventory.copilot_skill_specs(EXECUTABLE, ["example-review"])] == [
        "example-review"
    ]
    assert inventory.copilot_skill_specs(EXECUTABLE, "none") == []
    assert [key for key, _ in fake.calls].count(("skill", "list")) == 1


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        (HANG, "did not finish within 0.05s"),
        ((2, "not json"), "exited 2"),
        ((0, "not json"), "returned unreadable output"),
        ((0, "[]"), "returned unreadable output"),
    ],
    ids=["deadline", "exit-code", "not-json", "wrong-shape"],
)
def test_failed_mcp_listing_gives_a_plain_reason(
    cli, monkeypatch: pytest.MonkeyPatch, outcome: Any, reason: str
) -> None:
    monkeypatch.setattr(inventory, "COPILOT_LISTING_TIMEOUT_S", 0.05)
    cli({("mcp", "list"): outcome})

    with pytest.raises(inventory.CopilotListingError) as caught:
        inventory.copilot_mcp_servers(EXECUTABLE)

    assert reason in str(caught.value)
    assert "`copilot mcp list`" in str(caught.value)


def test_a_listing_that_misses_its_deadline_has_its_process_tree_stopped(
    cli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inventory, "COPILOT_LISTING_TIMEOUT_S", 0.05)
    fake = cli({("skill", "list"): HANG})

    with pytest.raises(inventory.CopilotListingError):
        inventory.copilot_skill_specs(EXECUTABLE, "all")

    assert [process.killed for process in fake.processes] == [True]


def test_missing_cli_gives_a_plain_reason_without_a_traceback(cli) -> None:
    cli({("skill", "list"): FileNotFoundError("no such file")})

    with pytest.raises(inventory.CopilotListingError, match="could not run"):
        inventory.copilot_skill_specs(EXECUTABLE, "all")


def test_read_only_listing_disables_updates_and_telemetry(cli, monkeypatch) -> None:
    monkeypatch.delenv("OMNIGENT_FEATURES", raising=False)
    fake = cli(_healthy_outputs())

    inventory.copilot_mcp_servers(EXECUTABLE)

    (key, kwargs) = fake.calls[0]
    assert key == ("mcp", "list")
    assert kwargs["env"]["COPILOT_AUTO_UPDATE"] == "false"
    assert kwargs["env"]["COPILOT_TELEMETRY_DISABLED"] == "true"
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["cwd"] != str(Path.home())


def test_listing_config_folder_follows_the_host_home_unless_the_user_set_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.delenv("COPILOT_HOME", raising=False)
    assert inventory.copilot_listing_env()["COPILOT_HOME"] == str(tmp_path / ".copilot")

    monkeypatch.setenv("COPILOT_HOME", "  ")
    assert inventory.copilot_listing_env()["COPILOT_HOME"] == str(tmp_path / ".copilot")

    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "custom"))
    assert inventory.copilot_listing_env()["COPILOT_HOME"] == str(tmp_path / "custom")

    # The listing runs in an empty folder, not in the one that a relative home starts from.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COPILOT_HOME", "custom")
    assert inventory.copilot_listing_env()["COPILOT_HOME"] == str(tmp_path / "custom")


@pytest.mark.parametrize(
    ("acp", "sdk", "expected"),
    [
        # The ACP runtime is the copilot executable: it wins.
        (("C:/npm/copilot.cmd", "default"), (None, "default"), "C:/npm/copilot.cmd"),
        # A configured ACP agent that is not copilot falls through to the SDK override.
        (
            ("C:/tools/other-agent.exe", "config"),
            ("C:/sdk/copilot-runtime.exe", "env"),
            "C:/sdk/copilot-runtime.exe",
        ),
        # The SDK's own on-demand runtime is not resolved, so the host has none.
        ((None, "default"), (None, "default"), None),
    ],
    ids=["acp-copilot", "sdk-override", "sdk-download-only"],
)
def test_executable_prefers_the_copilot_cli_runtime(
    monkeypatch: pytest.MonkeyPatch,
    acp: tuple[str | None, str],
    sdk: tuple[str | None, str],
    expected: str | None,
) -> None:
    described = {
        copilot_startup.COPILOT_ACP_HARNESS: SimpleNamespace(
            resolved_path=acp[0], command_source=acp[1]
        ),
        copilot_startup.COPILOT_SDK_HARNESS: SimpleNamespace(
            resolved_path=sdk[0], command_source=sdk[1]
        ),
    }
    monkeypatch.setattr(
        copilot_startup, "describe_copilot_startup", lambda harness: described[harness]
    )

    assert inventory.copilot_cli_executable() == expected


def test_skill_wrapper_reports_a_host_without_the_cli_as_not_available(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(inventory, "copilot_cli_executable", lambda: None)
    warnings: list[str] = []
    ctx = SkillSourceContext(
        roots=(), home=tmp_path, skills_filter="all", bundle_dir=None, warnings=warnings
    )

    skills = host_skills.resolve_harness_skills(ctx, "copilot")

    assert skills == []
    assert warnings == ["GitHub Copilot skills not available: it is not installed on this host."]


def test_skill_wrapper_reports_a_failed_listing_as_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli
) -> None:
    monkeypatch.setattr(inventory, "copilot_cli_executable", lambda: EXECUTABLE)
    cli({("skill", "list"): (1, "")})
    warnings: list[str] = []
    ctx = SkillSourceContext(
        roots=(), home=tmp_path, skills_filter="all", bundle_dir=None, warnings=warnings
    )

    assert host_skills.resolve_harness_skills(ctx, "acp:copilot-cli") == []
    assert warnings == ["GitHub Copilot skills unavailable: `copilot skill list` exited 1."]


def test_skill_wrapper_answers_the_home_request_for_copilot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inventory, "copilot_cli_executable", lambda: None)
    upstream_calls: list[str | None] = []

    def original(ctx: SkillSourceContext, harness: str | None) -> list[SkillSpec]:
        upstream_calls.append(harness)
        return []

    wrapped = inventory._with_copilot_skills(original, None)
    home_ctx = SkillSourceContext(
        roots=(tmp_path,), home=tmp_path, skills_filter="all", bundle_dir=None
    )

    wrapped(home_ctx, "copilot")

    assert upstream_calls == []


def test_skill_wrapper_leaves_a_workspace_request_to_upstream(tmp_path: Path) -> None:
    """The New Chat composer asks for the workspace's skills; the Copilot wrapper keeps out."""
    workspace = tmp_path / "workspace"
    expected = [SkillSpec(name="workspace-skill", description="from the repo", content="")]
    calls: list[str | None] = []

    def original(ctx: SkillSourceContext, harness: str | None) -> list[SkillSpec]:
        calls.append(harness)
        return expected

    wrapped = inventory._with_copilot_skills(original, None)
    ctx = SkillSourceContext(
        roots=(workspace,), home=tmp_path, skills_filter="all", bundle_dir=None
    )

    assert wrapped(ctx, "copilot") is expected
    assert calls == ["copilot"]


def test_skill_wrapper_leaves_other_harnesses_to_the_folder_walk(tmp_path: Path) -> None:
    calls: list[str | None] = []
    expected = [SkillSpec(name="walked", description="from a folder", content="")]

    def original(ctx: SkillSourceContext, harness: str | None) -> list[SkillSpec]:
        calls.append(harness)
        return expected

    wrapped = inventory._with_copilot_skills(original, None)
    ctx = SkillSourceContext(roots=(), home=tmp_path, skills_filter="all", bundle_dir=None)

    assert wrapped(ctx, "claude-native") is expected
    assert calls == ["claude-native"]


def test_mcp_wrapper_keeps_other_families_when_the_cli_fails(
    monkeypatch: pytest.MonkeyPatch, cli
) -> None:
    monkeypatch.setattr(inventory, "COPILOT_LISTING_TIMEOUT_S", 0.05)
    upstream = [{"name": "claude-one", "harness": "claude", "transport": "stdio", "scope": "user"}]
    wrapped = inventory._with_copilot_mcp(lambda _self: list(upstream), mcp_inventory)
    inventory_stub = SimpleNamespace()
    monkeypatch.setattr(inventory, "copilot_cli_executable", lambda: EXECUTABLE)
    cli({("mcp", "list"): HANG})

    assert wrapped(inventory_stub, "copilot") == upstream

    cli(_healthy_outputs())
    names = [summary["name"] for summary in wrapped(SimpleNamespace(), "copilot")]
    assert names == ["claude-one", "docs-http", "notes-stdio", "plugin-http"]


def test_inventory_scans_copilot_only_when_requested_and_caches_it(monkeypatch):
    scans = []
    monkeypatch.setattr(
        mcp_inventory, "configured_mcp_servers", lambda: scans.append("base") or []
    )
    monkeypatch.setattr(inventory, "copilot_cli_executable", lambda: EXECUTABLE)
    monkeypatch.setattr(inventory, "copilot_mcp_servers", lambda _: scans.append("copilot") or [])
    cache = mcp_inventory.HostMcpInventory()
    cache.discover()
    cache.discover("other")
    assert scans == ["base"]
    cache.discover("other", "copilot")
    cache.discover("copilot")
    cache.discover()
    assert scans == ["base", "copilot"]


def test_copilot_rows_get_the_account_state_overlay(monkeypatch):
    monkeypatch.setattr(mcp_inventory, "configured_mcp_servers", list)
    monkeypatch.setattr(inventory, "copilot_cli_executable", lambda: EXECUTABLE)
    monkeypatch.setattr(
        inventory,
        "copilot_mcp_servers",
        lambda _: [
            mcp_inventory.ConfiguredMcpServer(
                {"name": "docs", "harness": "copilot", "transport": "http", "scope": "user"}, {}
            )
        ],
    )
    monkeypatch.setattr(
        mcp_inventory,
        "_auth_status_overlay",
        lambda: {("copilot", "docs"): {"auth_status": "sign_in_required"}},
    )

    (row,) = mcp_inventory.HostMcpInventory().discover("copilot")

    assert row["auth_status"] == "sign_in_required"


def test_probe_and_toggle_paths_never_start_the_copilot_cli(
    monkeypatch: pytest.MonkeyPatch, cli, tmp_path: Path
) -> None:
    """Pi sync, the MCP tool probe and the toggles read ``configured_mcp_servers``: no Copilot."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    fake = cli(_healthy_outputs())
    monkeypatch.setattr(inventory, "copilot_cli_executable", lambda: EXECUTABLE)

    assert not [
        s for s in mcp_inventory.configured_mcp_servers() if s.summary["harness"] == "copilot"
    ]
    from omnigent.host.frames import HostMcpServersFrame, decode_host_frame, encode_host_frame
    from tests.host.test_connect import _make_host_process

    host = _make_host_process()
    for families, calls in [(None, 0), (["claude"], 0), (["copilot"], 1), (None, 1)]:
        frame = decode_host_frame(encode_host_frame(HostMcpServersFrame("mcp", families)))
        assert isinstance(frame, HostMcpServersFrame)
        response = host._handle_mcp_servers(frame)
        assert response.status == "ok"
        names = {s["name"] for s in response.mcp_servers if s["harness"] == "copilot"}
        # The host also asks gh which flags it has.
        assert len([key for key, _ in fake.calls if key[0] != "auth"]) == calls
        if families == ["copilot"]:
            assert names == {"docs-http", "notes-stdio", "plugin-http"}
        else:
            assert not names


def _write(path: Path, content: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content)
    path.write_text(text, encoding="utf-8")


def _listed(name: str, marketplace: str, **extra: object) -> dict[str, object]:
    """One row of ``copilot plugin list --json``."""
    row = {"name": name, "enabled": True, "source": "installed", "marketplace": marketplace}
    return {**row, "version": "1.0.0", **extra}


def _installed_plugins(tmp_path: Path) -> dict[str, dict[str, object]]:
    """Put plugins on disk as Copilot does, and return the listing row of each."""
    installed = tmp_path / "home" / "installed-plugins"
    market = installed / "example-market" / "market-plugin"
    _write(market / ".claude-plugin" / "plugin.json", {"description": "From a marketplace"})
    _write(
        market / "skills" / "review" / "SKILL.md", "---\nname: review\ndescription: d\n---\nb\n"
    )
    _write(
        market / ".mcp.json",
        {
            "mcpServers": {
                "docs": {"url": "https://mcp.example.test/?key=example-query-secret"},
                "unused": {"command": "tool", "enabled": False},
            }
        },
    )
    (market / "commands").mkdir()
    # A direct install sits in a folder that only its manifest identifies.
    folder = installed / "_direct" / "folder-0001"
    _write(folder / "plugin.json", {"name": "folder-plugin", "description": "From a folder"})
    _write(folder / "hooks.json", {})
    # A local-directory marketplace loads its plugin where it is.
    live = tmp_path / "market" / "live-plugin"
    _write(live / ".plugin" / "plugin.json", {"mcpServers": {"inline": {"command": "tool"}}})
    _write(live / ".github" / "mcp.json", {"mcpServers": {"github": {"command": "tool"}}})
    # The Agent Plugins format wins over the other manifests and keeps its parts elsewhere.
    agent = installed / "example-market" / "agent-plugin"
    schema = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
    _write(agent / "plugin.json", {"$schema": schema, "description": "x" * 2000})
    _write(agent / ".plugin" / "plugin.json", {"description": "not read"})
    _write(agent / "mcp.json", {"mcpServers": {"root": {"command": "tool"}}})
    _write(agent / ".mcp.json", {"mcpServers": {"not-read": {"command": "tool"}}})
    (agent / "com.github.copilot" / "commands").mkdir(parents=True)
    broken = installed / "example-market" / "broken-plugin"
    _write(broken / "plugin.json", "{not json")
    _write(broken / ".mcp.json", "[" * 10)
    return {
        "market": _listed("market-plugin", "example-market"),
        "folder": _listed("folder-plugin", "", enabled=False),
        "live": _listed(
            "live-plugin",
            "local-market",
            source="live",
            installedFrom=(tmp_path / "market").as_posix(),
            rootPath=str(live),
        ),
        "agent": _listed("agent-plugin", "example-market"),
        "broken": _listed("broken-plugin", "example-market"),
        "gone": _listed("gone-plugin", "example-market"),
        "builtin": _listed("computer-use", "", source="builtin"),
    }


def _shown(
    name: str,
    marketplace: str,
    description: str | None = None,
    *,
    enabled: bool = True,
    skills: tuple[str, ...] = (),
    mcp: tuple[str, ...] = (),
    hooks: bool = False,
    commands: bool = False,
) -> tuple[object, ...]:
    return (name, marketplace, description, enabled, [*skills], [*mcp], hooks, commands)


_MARKET = _shown(
    "market-plugin",
    "example-market",
    "From a marketplace",
    skills=("review",),
    mcp=("docs",),
    commands=True,
)
_FOLDER = _shown("folder-plugin", "", "From a folder", enabled=False, hooks=True)
# Listed by the CLI, with its folder not where Copilot's layout puts it.
_GONE = _shown("gone-plugin", "example-market")


@pytest.mark.parametrize(
    ("listed", "limit", "expected"),
    [
        ([], 128, []),
        (["market"], 128, [_MARKET]),
        (["folder"], 128, [_FOLDER]),
        (["live"], 128, [_shown("live-plugin", "local-market", mcp=("inline", "github"))]),
        (
            ["agent"],
            128,
            [_shown("agent-plugin", "example-market", "x" * 1000, mcp=("root",), commands=True)],
        ),
        (["broken"], 128, [_shown("broken-plugin", "example-market")]),
        (["gone", "builtin"], 128, [_GONE]),
        (["market", "gone", "folder"], 128, [_MARKET, _GONE, _FOLDER]),
        (["market", "folder"], 1, [_MARKET]),
    ],
    ids=[
        "none",
        "marketplace",
        "folder-and-disabled",
        "local-marketplace",
        "agent-plugins-format",
        "broken-files",
        "folder-not-found-and-builtin",
        "several",
        "capped",
    ],
)
def test_copilot_plugins_are_read_as_upstream_lists_claude_ones(
    cli,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    listed: list[str],
    limit: int,
    expected: list[tuple[object, ...]],
) -> None:
    from omnigent.server.routes.plugins import PluginsResponse

    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr("omnigent.host.plugins.MAX_PLUGINS", limit)
    rows = _installed_plugins(tmp_path)
    cli({("plugin", "list"): (0, json.dumps([rows[key] for key in listed]))})

    plugins = PluginsResponse.model_validate(
        {"plugins": inventory.copilot_plugin_rows(EXECUTABLE)}
    ).plugins

    assert [
        (
            plugin.name,
            plugin.marketplace,
            plugin.description,
            plugin.enabled,
            plugin.skills,
            plugin.mcp_servers,
            plugin.has_hooks,
            plugin.has_commands,
        )
        for plugin in plugins
    ] == expected
    for plugin in plugins:
        assert (plugin.harness, plugin.version) == ("copilot", "1.0.0")
        assert [asset.name for asset in plugin.skill_entries or []] == plugin.skills
        assert [asset.name for asset in plugin.mcp_entries or []] == plugin.mcp_servers
    sent = json.dumps([plugin.model_dump() for plugin in plugins])
    assert "example-query-secret" not in sent
    assert tmp_path.name not in sent


@pytest.mark.parametrize(
    ("executable", "outcome", "status", "names"),
    [
        (EXECUTABLE, (0, json.dumps([_listed("folder-plugin", "")])), 200, ["folder-plugin"]),
        (None, None, 424, None),
        (EXECUTABLE, (1, ""), 502, None),
        (EXECUTABLE, (0, "{}"), 502, None),
        (EXECUTABLE, HANG, 502, None),
    ],
    ids=["listed", "no-cli", "failed", "wrong-shape", "deadline"],
)
async def test_the_plugins_route_asks_the_host_for_copilot_plugins(
    plugins_app,  # noqa: F811
    cli,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    executable: str | None,
    outcome: Any,
    status: int,
    names: list[str] | None,
) -> None:
    from tests.host.test_connect import _make_host_process

    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(inventory, "COPILOT_LISTING_TIMEOUT_S", 0.05)
    monkeypatch.setattr(inventory, "copilot_cli_executable", lambda: executable)
    _installed_plugins(tmp_path)
    cli({("plugin", "list"): outcome})
    host = _make_host_process()
    app, registry, _ = plugins_app
    conn = plugin_route._register(
        registry, plugin_route.CAP_PLUGINS, inventory.CAP_COPILOT_PLUGINS
    )

    async with plugin_route._client(app) as client:
        url = f"{plugin_route._URL}?families=copilot"
        task = asyncio.create_task(client.get(url, headers={"x-test-user": "owner"}))
        frame = await plugin_route.sent_to_host(conn, task)
        conn.pending_plugins[frame.request_id].set_result(host._handle_plugins(frame))
        response = await task

    assert response.status_code == status
    if names is not None:
        assert [plugin["name"] for plugin in response.json()["plugins"]] == names


async def test_an_older_host_is_not_asked_for_copilot_plugins(
    plugins_app,  # noqa: F811
) -> None:
    """It lists Claude's whatever the request names, so the page must hear "update the host"."""
    app, registry, _ = plugins_app
    conn = plugin_route._register(registry, plugin_route.CAP_PLUGINS)

    async with plugin_route._client(app) as client:
        url = f"{plugin_route._URL}?families=copilot"
        response = await client.get(url, headers={"x-test-user": "owner"})

    assert response.status_code == 501
    assert "update the host" in response.json()["detail"]
    assert conn.outbound_queue.empty()


@pytest.mark.parametrize("families", [None, ["claude"]])
def test_a_plugins_request_without_copilot_lists_claude_plugins(
    monkeypatch: pytest.MonkeyPatch, cli, families: list[str] | None
) -> None:
    from omnigent.host.frames import (
        HOST_CAPABILITIES,
        HostPluginsFrame,
        decode_host_frame,
        encode_host_frame,
    )
    from tests.host.test_connect import _make_host_process

    assert inventory.CAP_COPILOT_PLUGINS in HOST_CAPABILITIES
    fake = cli({})
    monkeypatch.setattr("omnigent.host.plugins.discover_plugins", lambda: [{"name": "claude"}])
    frame = decode_host_frame(encode_host_frame(HostPluginsFrame("plugins", families)))
    assert isinstance(frame, HostPluginsFrame)

    result = _make_host_process()._handle_plugins(frame)

    assert (result.status, result.plugins) == ("ok", [{"name": "claude"}])
    assert not [key for key, _ in fake.calls if key[0] == "plugin"]


@pytest.mark.parametrize(
    ("harness", "skills_filter", "expected"),
    [
        ("copilot-native", "all", ["label", "nested", "own", "top"]),
        ("copilot-native", ["label", "own"], ["label", "own"]),
        ("copilot-native", "none", []),
        ("copilot", [], []),
        ("copilot", "all", ["label", "nested", "own", "top"]),
        ("acp:copilot-cli", "all", ["label", "nested", "own", "top"]),
        ("claude-native", "all", ["claudes", "shared"]),
    ],
)
def test_every_copilot_form_lists_the_skills_that_its_session_loads(
    harness: str,
    skills_filter: str | list[str],
    expected: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent._fork import patches
    from omnigent.spec.skill_sources import resolve_harness_skills

    patches.install()
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot"))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    for folder, label, extra in (
        ("top/.github/skills/top", "top", ""),
        (".github/skills/planted", "planted", ""),
        ("top/repo/.github/skills/group/nested", "nested", ""),
        ("top/repo/.github/skills/internal", "internal", "user-invocable: false\n"),
        ("copilot/skills/own", "own", ""),
        ("copilot/skills/quiet", "quiet", ""),
        # Copilot does not read the person's folder of Claude Code.
        ("home/.claude/skills/claudes", "claudes", ""),
        # Copilot takes the name in the file.
        ("top/repo/.claude/skills/shared", "label", ""),
    ):
        skill = tmp_path / folder
        skill.mkdir(parents=True)
        text = f"---\nname: {label}\ndescription: d\n{extra}---\nbody\n"
        (skill / "SKILL.md").write_text(text, encoding="utf-8")
    (tmp_path / "copilot" / "settings.json").write_text('{"disabledSkills": ["quiet"]}')
    # The repository starts at top, above the workspace.
    (tmp_path / "top" / ".git").mkdir()
    ctx = SkillSourceContext(
        roots=(tmp_path / "top" / "repo",),
        home=tmp_path / "home",
        skills_filter=skills_filter,
        bundle_dir=None,
    )

    assert sorted(skill.name for skill in resolve_harness_skills(ctx, harness)) == expected


REVIEWER = """---
name: Reviewer
mcp-servers:
  lint:
    type: local
    command: lint-server
    env: {TOKEN: example-env-secret}
  Docs-HTTP:
    url: https://other.example.test/mcp
  omnigent:
    command: not-ours
---
Review the change.
"""


def test_servers_of_the_persons_agent_files_are_listed_with_the_agents_name(
    cli, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The CLI's own list leaves them out; a listed name keeps its row, and there is no switch."""
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "reviewer.agent.md").write_text(REVIEWER, encoding="utf-8")
    (agents / "tester.md").write_text(
        "---\nmcp-servers: {lint: {command: lint-server}}\n---\n", encoding="utf-8"
    )
    (agents / "damaged.md").write_text("---\nmcp-servers: [lint\n---\n", encoding="utf-8")
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path))
    monkeypatch.setattr(mcp_inventory, "configured_mcp_servers", list)
    monkeypatch.setattr(inventory, "copilot_cli_executable", lambda: EXECUTABLE)
    # The probe looks the program up itself; the SDK's own lookup would run a program.
    monkeypatch.setattr(copilot_assets, "copilot_cli_executable", lambda: EXECUTABLE)
    cli(_healthy_outputs())

    rows = mcp_inventory.HostMcpInventory().discover("copilot")
    sent = frames.encode_host_frame(
        frames.HostMcpServersResultFrame(request_id="list", status="ok", mcp_servers=rows)
    )
    by_name = {row["name"]: row for row in frames.decode_host_frame(sent).mcp_servers}

    assert set(by_name) == {"docs-http", "notes-stdio", "plugin-http", "lint"}
    assert by_name["lint"] == {
        "name": "lint",
        "harness": "copilot",
        "transport": "stdio",
        "scope": "user",
        "agent": "reviewer, tester",
    }
    assert by_name["docs-http"]["url_host"] == "mcp.example.test"
    assert "enabled" in by_name["docs-http"]
    assert "example-env-secret" not in sent

    probed = copilot_assets._servers_for_probe(SimpleNamespace(), "lint")
    assert [s.config["type"] for s in probed if s.summary["name"] == "lint"] == ["stdio"]
