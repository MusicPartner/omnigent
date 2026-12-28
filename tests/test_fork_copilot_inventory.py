"""Copilot CLI inventory family: real ``list --json`` shapes, bounded listings and host wiring."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent._fork import copilot_inventory as inventory
from omnigent._fork import harness_startup_copilot as copilot_startup
from omnigent.host import mcp_inventory
from omnigent.host import plugins as host_plugins
from omnigent.host import skills as host_skills
from omnigent.inner import _proc
from omnigent.server.routes.plugins import PluginsResponse
from omnigent.spec.skill_sources import SkillSourceContext
from omnigent.spec.types import SkillSpec

FIXTURES = Path(__file__).parent / "_fixtures" / "copilot_cli"
EXECUTABLE = "copilot.cmd"
HEX_64 = re.compile(r"^[0-9a-f]{64}$")
SECRET_VALUES = (
    "example-query-secret",
    "example-header-secret",
    "example-env-secret",
    "/home/example",
)
HANG = object()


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
        ("plugin", "list"): (0, _fixture_text("plugin_list.json")),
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


def test_plugin_rows_attribute_bundled_servers_and_fit_the_route_model(cli) -> None:
    cli(_healthy_outputs())

    rows = inventory.copilot_plugin_rows(EXECUTABLE)

    assert [row["name"] for row in rows] == ["example-plugin"]
    row = rows[0]
    assert row["harness"] == "copilot"
    assert row["marketplace"] == "example-market"
    assert row["enabled"] is True
    assert row["mcp_servers"] == ["plugin-http"]
    assert row["skills"] == [] and row["has_hooks"] is False
    assert HEX_64.match(str(row["id"]))
    # The route model also checks the 64-hex asset ids of the plugin and its servers.
    PluginsResponse.model_validate({"plugins": rows})


def test_plugin_rows_still_report_when_server_attribution_fails(cli) -> None:
    outputs = _healthy_outputs()
    outputs[("mcp", "list")] = (1, "")
    cli(outputs)

    rows = inventory.copilot_plugin_rows(EXECUTABLE)

    assert [row["name"] for row in rows] == ["example-plugin"]
    assert rows[0]["mcp_servers"] == []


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

    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "custom"))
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


def test_plugin_wrapper_caps_the_combined_list(monkeypatch: pytest.MonkeyPatch) -> None:
    upstream = [{"name": f"claude-{index}"} for index in range(host_plugins.MAX_PLUGINS)]
    wrapped = inventory._with_copilot_plugins(lambda families: list(upstream), None)
    monkeypatch.setattr(inventory, "_listing_or_empty", lambda what, read: [{"name": "copilot"}])

    plugins = wrapped(("claude", "copilot"))

    assert len(plugins) == host_plugins.MAX_PLUGINS
    assert plugins[-1] == {"name": f"claude-{host_plugins.MAX_PLUGINS - 1}"}


def test_plugin_wrapper_lists_copilot_rows_only_when_the_request_names_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def upstream(families: Any) -> list[dict[str, object]]:
        return [{"name": "claude-one"}] if "claude" in families else []

    wrapped = inventory._with_copilot_plugins(upstream, None)
    listed: list[str] = []

    def listing(what: str, read: Any) -> list[dict[str, object]]:
        listed.append(what)
        return [{"name": "copilot-one"}]

    monkeypatch.setattr(inventory, "_listing_or_empty", listing)

    assert wrapped() == [{"name": "claude-one"}]
    assert wrapped(["copilot"]) == [{"name": "copilot-one"}]
    assert listed == ["plugins"]


@pytest.mark.parametrize(
    ("harness", "skills_filter", "expected"),
    [
        ("copilot-native", "all", ["label", "nested", "own", "top"]),
        ("copilot-native", ["label", "own"], ["label", "own"]),
        ("copilot-native", "none", []),
        ("copilot", "all", ["shared"]),
        ("claude-native", "all", ["shared"]),
    ],
)
def test_the_copilot_terminal_lists_the_folders_that_only_copilot_reads(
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
        # Copilot's terminal takes the name in the file.
        ("top/repo/.claude/skills/shared", "label", ""),
    ):
        skill = tmp_path / folder
        skill.mkdir(parents=True)
        text = f"---\nname: {label}\ndescription: d\n{extra}---\nbody\n"
        (skill / "SKILL.md").write_text(text, encoding="utf-8")
    # The repository starts at top, above the workspace.
    (tmp_path / "top" / ".git").mkdir()
    ctx = SkillSourceContext(
        roots=(tmp_path / "top" / "repo",),
        home=tmp_path / "home",
        skills_filter=skills_filter,
        bundle_dir=None,
    )

    assert sorted(skill.name for skill in resolve_harness_skills(ctx, harness)) == expected
