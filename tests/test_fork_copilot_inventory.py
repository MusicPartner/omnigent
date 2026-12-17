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


def _fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeCli:
    """Stand-in for ``subprocess.run`` keyed by the listing's arguments.

    Each value is ``(return code, stdout)`` or an exception to raise.
    """

    def __init__(self, outputs: dict[tuple[str, ...], Any]) -> None:
        self.outputs = outputs
        self.calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        key = tuple(argv[1:-1])
        self.calls.append((key, kwargs))
        outcome = self.outputs[key]
        if isinstance(outcome, BaseException):
            raise outcome
        return_code, stdout = outcome
        return subprocess.CompletedProcess(argv, return_code, stdout, "")


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[tuple[str, ...], Any]], FakeCli]:
    """Install a :class:`FakeCli` as the process runner for the listing module."""

    def install(outputs: dict[tuple[str, ...], Any]) -> FakeCli:
        fake = FakeCli(outputs)
        monkeypatch.setattr(subprocess, "run", fake)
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
        (subprocess.TimeoutExpired(cmd="copilot", timeout=10), "timed out after 10s"),
        ((2, "not json"), "exited 2"),
        ((0, "not json"), "returned unreadable output"),
        ((0, "[]"), "returned unreadable output"),
    ],
    ids=["timeout", "exit-code", "not-json", "wrong-shape"],
)
def test_failed_mcp_listing_gives_a_plain_reason(cli, outcome: Any, reason: str) -> None:
    cli({("mcp", "list"): outcome})

    with pytest.raises(inventory.CopilotListingError) as caught:
        inventory.copilot_mcp_servers(EXECUTABLE)

    assert reason in str(caught.value)
    assert "`copilot mcp list`" in str(caught.value)


def test_missing_cli_gives_a_plain_reason_without_a_traceback(cli) -> None:
    cli({("skill", "list"): FileNotFoundError("no such file")})

    with pytest.raises(inventory.CopilotListingError, match="could not be run"):
        inventory.copilot_skill_specs(EXECUTABLE, "all")


def test_listing_runs_with_privacy_switches_from_an_empty_directory(cli) -> None:
    fake = cli(_healthy_outputs())

    inventory.copilot_mcp_servers(EXECUTABLE)

    (key, kwargs) = fake.calls[0]
    assert key == ("mcp", "list")
    assert kwargs["env"]["COPILOT_AUTO_UPDATE"] == "false"
    assert kwargs["env"]["COPILOT_TELEMETRY_DISABLED"] == "true"
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["timeout"] == inventory.COPILOT_LISTING_TIMEOUT_S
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
    assert warnings == ["Copilot skills not available: no Copilot CLI on this host."]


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
    assert warnings == ["Copilot skills unavailable: `copilot skill list` exited 1."]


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
    upstream = [mcp_inventory.ConfiguredMcpServer({"name": "claude-one", "harness": "claude"}, {})]
    wrapped = inventory._with_copilot_mcp(lambda: list(upstream), None)
    monkeypatch.setattr(inventory, "copilot_cli_executable", lambda: EXECUTABLE)
    cli({("mcp", "list"): subprocess.TimeoutExpired(cmd="copilot", timeout=10)})

    assert wrapped() == upstream

    cli(_healthy_outputs())
    names = [server.summary["name"] for server in wrapped()]
    assert names == ["claude-one", "docs-http", "notes-stdio", "plugin-http"]


def test_plugin_wrapper_caps_the_combined_list(monkeypatch: pytest.MonkeyPatch) -> None:
    upstream = [{"name": f"claude-{index}"} for index in range(host_plugins.MAX_PLUGINS)]
    wrapped = inventory._with_copilot_plugins(lambda: list(upstream), None)
    monkeypatch.setattr(inventory, "_listing_or_empty", lambda what, read: [{"name": "copilot"}])

    plugins = wrapped()

    assert len(plugins) == host_plugins.MAX_PLUGINS
    assert plugins[-1] == {"name": f"claude-{host_plugins.MAX_PLUGINS - 1}"}
