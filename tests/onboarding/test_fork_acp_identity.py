"""Fork tests: an ACP entry is what its command starts (``omnigent/acp_builtin_agents.py``)."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from omnigent import harness_plugins
from omnigent._fork import acp_identity, patches
from omnigent._fork.acp_identity import FORMER_IDS, former_ids
from omnigent.acp_builtin_agents import builtin_acp_harness
from omnigent.harness_entries import harness_entry
from omnigent.host import frames
from omnigent.inner.acp_copilot_policy_hook import drives_copilot_cli
from omnigent.onboarding import (
    acp_auth,
    copilot_cli_login,
    harness_install,
    harness_readiness,
    harness_report,
)
from omnigent.onboarding.fork_acp_readiness import acp_start

patches.install()

BUILT_IN = "copilot-cli"


def _config(*agents: tuple[str, str]) -> dict[str, object]:
    return {"acp": {"agents": [{"name": name, "command": command} for name, command in agents]}}


def _slugs(*agents: tuple[str, str]) -> list[str]:
    return [agent.slug for agent in acp_auth.acp_agents(_config(*agents))]


@pytest.mark.parametrize(
    "command",
    [
        "copilot --acp",
        "copilot.exe --acp",
        # GitHub's documentation starts it so; stdio is the default.
        "copilot --acp --stdio",
        "copilot --stdio --acp",
        "/opt/gh/copilot --acp",
        '"C:/Program Files/gh/copilot.cmd" --acp',
        "'C:/Program Files/gh/Copilot.EXE' \"--acp\"",
        r"C:\Tools\copilot.cmd --acp",
    ],
)
def test_the_built_ins_command_is_the_built_in_under_any_name(command: str) -> None:
    config = _config(("CoPilot ACP", command))

    (agent,) = acp_auth.acp_agents(config)

    assert (agent.slug, agent.name, agent.command) == (BUILT_IN, "Copilot ACP", command)
    # A session from before the rule carries the id of the name.
    assert acp_auth.resolve_acp_agent("copilot-acp", config) == agent
    assert former_ids(config) == {"copilot-acp": BUILT_IN}
    assert acp_auth.acp_file_mentions_map(config) == {
        "acp:copilot-acp": True,
        "acp:copilot-cli": True,
    }


@pytest.mark.parametrize(
    ("agents", "slugs"),
    [
        # Other arguments: a second entry in the built-in's family, under the person's name.
        ([("Review", "copilot --acp --model x")], ["copilot-cli--review"]),
        ([("Copilot CLI fast", "copilot --acp -s")], ["copilot-cli--copilot-cli-fast"]),
        ([("Fetched", "npx -y @github/copilot --acp")], ["copilot-cli--fetched"]),
        # The CLI then runs another version than the built-in entry.
        ([("Pinned", "copilot --acp --no-auto-update")], ["copilot-cli--pinned"]),
        # The entry named after the built-in sets it up, so a plain one is not the same.
        ([("Copilot CLI", "copilot --acp --model x")], ["copilot-cli"]),
        (
            [("Plain", "copilot --acp"), ("Copilot CLI", "copilot --acp --model x")],
            ["copilot-cli--plain", "copilot-cli"],
        ),
        (
            [("Old", "copilot --acp"), ("Review", "copilot --acp --model x")],
            ["copilot-cli", "copilot-cli--review"],
        ),
        # Another program cannot take an id of the built-in.
        ([("Copilot CLI", "other-agent --acp")], ["custom-copilot-cli"]),
        ([("Copilot CLI", "npx other-agent --acp")], ["custom-copilot-cli"]),
        ([("Fetched", "npx copilot --acp")], ["copilot-cli--fetched"]),
        ([("Copilot CLI helper", "copilot-helper --acp")], ["copilot-cli-helper"]),
        # Any other agent keeps the id of its name.
        ([("Coder", "coder acp"), ("Coder", "coder acp")], ["coder", "coder-2"]),
        ([("Broken", '"unbalanced')], ["broken"]),
        # A new id is cut to what the server accepts, and never repeats one.
        ([("a" * 60, "copilot --acp -s")], ["copilot-cli--" + "a" * 35]),
        (
            [("a" * 40, "copilot --acp -s"), ("a" * 41, "copilot --acp -s")],
            ["copilot-cli--" + "a" * 35, "copilot-cli--" + "a" * 31 + "-2"],
        ),
    ],
)
def test_the_command_decides_the_id(agents: list[tuple[str, str]], slugs: list[str]) -> None:
    assert _slugs(*agents) == slugs


@pytest.mark.parametrize(
    ("names", "kept"),
    [(("First", "Second"), "First"), (("First", "Copilot CLI"), "Copilot ACP")],
)
def test_entries_for_the_same_built_in_are_one(names: tuple[str, str], kept: str) -> None:
    config = _config(*((name, "copilot --acp") for name in names))

    assert [(a.slug, a.name) for a in acp_auth.acp_agents(config)] == [(BUILT_IN, kept)]
    for name in names:
        resolved = acp_auth.resolve_acp_agent(acp_auth.slugify(name), config)
        assert resolved is not None and resolved.name == kept


@pytest.mark.parametrize(
    "spelling",
    ["CoPilot ACP", "CoPilot-ACP", "copilot acp", "Copilot CLI", "Github Copilot CLI"],
)
def test_no_reader_shows_an_old_spelling_and_a_save_keeps_it(
    spelling: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    config = _config((spelling, "copilot --acp"), ("My Copilot", "copilot --acp --model x"))
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(config))

    agents = acp_auth.acp_agents()
    resolved = acp_auth.resolve_acp_agent(BUILT_IN)
    assert resolved is not None
    rows = harness_plugins.harness_catalog()
    labels = {row["id"]: row["label"] for row in rows}

    assert [agent.name for agent in agents] == ["Copilot ACP", "My Copilot"]
    assert [agent.name for agent in acp_auth.acp_config_summary().agents] == [
        "Copilot ACP",
        "My Copilot",
    ]
    assert resolved.name == labels["acp:copilot-cli"] == "Copilot ACP"
    saved = acp_auth.acp_agents_settings(agents)["acp"]["agents"]  # type: ignore[index]
    assert [entry["name"] for entry in saved] == [spelling, "My Copilot"]


@pytest.mark.parametrize(
    "names",
    [
        ["CoPilot ACP", "Copilot-ACP"],
        ["CoPilot ACP", "Copilot ACP"],
        ["Copilot ACP", "CoPilot ACP"],
    ],
)
def test_a_save_keeps_two_spellings_of_the_built_in(
    names: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    config = _config(*((name, "copilot --acp") for name in names))
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(config))

    saved = acp_auth.acp_agents_settings(acp_auth.acp_agents())["acp"]["agents"]  # type: ignore[index]

    assert [entry["name"] for entry in saved] == names


@pytest.mark.parametrize(
    ("setting", "arguments"),
    [({"model": "small"}, ""), ({"env_passthrough": ["EXAMPLE_TOKEN"]}, ""), ({}, " --model x")],
)
def test_an_old_spelling_with_its_own_settings_is_named_as_the_web_names_it(
    setting: dict[str, object], arguments: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    command = f"copilot --acp{arguments}"
    # The second entry has another id, so it keeps the name the person gave it.
    config = _config(("Copilot CLI", command), ("Github Copilot CLI", "copilot --acp -s"))
    config["acp"]["agents"][0].update(setting)  # type: ignore[index]
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(config))

    agents = acp_auth.acp_agents()

    assert [(agent.name, agent.command) for agent in agents] == [
        ("Copilot ACP", command),
        ("Github Copilot CLI", "copilot --acp -s"),
    ]
    saved = acp_auth.acp_agents_settings(agents)["acp"]["agents"]  # type: ignore[index]
    assert saved == config["acp"]["agents"]  # type: ignore[index]


@pytest.mark.parametrize(
    "setting",
    [
        {"model": "small"},
        {"env_passthrough": ["EXAMPLE_TOKEN"]},
        {"omnigent_mcp": False},
        {"workspace_file_mentions": False},
    ],
)
def test_an_entry_with_its_own_settings_is_not_the_same(setting: dict[str, object]) -> None:
    config = _config(("Plain", "copilot --acp"), ("Mine", "copilot --acp"))
    config["acp"]["agents"][1].update(setting)  # type: ignore[index]

    agents = acp_auth.acp_agents(config)

    assert [agent.slug for agent in agents] == [BUILT_IN, "copilot-cli--mine"]
    # An old chat on it keeps those settings.
    assert acp_auth.resolve_acp_agent("mine", config) == agents[1]


def test_a_save_in_setup_keeps_every_entry_of_the_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    own = [
        ("First", "copilot --acp"),
        ("Second", "/opt/gh/copilot --acp"),
        ("Second", "/opt/gh/copilot --acp"),
        ("Coder", "coder acp"),
    ]
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(_config(*own)))
    shown = acp_auth.acp_agents()
    assert [agent.name for agent in shown] == ["First", "Coder"]

    def saved(entries: list[acp_auth.AcpAgentEntry]) -> list[tuple[str, str]]:
        block = acp_auth.acp_agents_settings(entries)["acp"]
        return [(a["name"], a["command"]) for a in block["agents"]]  # type: ignore[index]

    assert saved(shown) == own
    # Adding one, and removing the one that is shown, change only that entry.
    assert saved([*shown, acp_auth.AcpAgentEntry("new", "New", "new acp")]) == [
        *own,
        ("New", "new acp"),
    ]
    assert sorted(saved(shown[1:])) == sorted(own[1:])


def test_old_chats_on_the_built_ins_id_run_what_they_ran_or_say_why_not(
    tmp_path: Path, host: Path
) -> None:
    # The same program: the person's entry still sets up the built-in.
    config = _config(("Copilot CLI", "copilot --acp --model x"))
    resolved = acp_auth.resolve_acp_agent(BUILT_IN, config)
    assert resolved is not None and resolved.command == "copilot --acp --model x"

    # Another program: neither the built-in nor another entry takes over its chats.
    config = _config(("Copilot CLI", "npx other-agent --acp"), ("Plain", "copilot --acp"))
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(config))
    assert former_ids() == {"plain": "copilot-cli--plain"}
    assert acp_auth.resolve_acp_agent(BUILT_IN) is None
    assert acp_start("acp:plain").state is True
    start = acp_start("acp:copilot-cli")
    assert start.state is False
    assert "'Copilot CLI' in that host's config starts another program" in str(start.reason)
    assert harness_install.harness_setup_hint("acp:copilot-cli") == start.reason
    assert harness_readiness.configured_harness_map()["acp:copilot-cli"] is False

    # An id that is not the built-in's stays with its entry.
    config = _config(("Copilot CLI helper", "npx other-agent --acp"))
    assert acp_auth.resolve_acp_agent("copilot-cli-helper", config) is not None


@pytest.mark.parametrize(
    ("harness", "built_in"),
    [
        ("acp:copilot-cli", "acp:copilot-cli"),
        ("acp:copilot-cli--review", "acp:copilot-cli"),
        # An older host makes this id from the name of any agent.
        ("acp:copilot-cli-helper", None),
        ("acp:copilot-client", None),
        ("acp:copilot-acp", None),
        ("acp", None),
        ("copilot", None),
        (None, None),
    ],
)
def test_an_id_names_its_built_in(harness: str | None, built_in: str | None) -> None:
    assert builtin_acp_harness(harness) == built_in


@pytest.mark.parametrize(
    ("harness", "entry"),
    [
        ("claude-native", ("claude", "terminal")),
        ("claude", ("claude", "headless")),
        ("codex", ("codex", "headless")),
        ("native-copilot", ("copilot", "terminal")),
        ("github-copilot", ("copilot", "headless")),
        ("acp:copilot-cli--review", ("copilot", "acp")),
        # Another agent of a similar name, and one whose command is not known.
        ("acp:copilot-client", None),
        ("acp", None),
        ("pi-native", None),
        (None, None),
    ],
)
def test_an_id_tells_its_program_and_kind(
    harness: str | None, entry: tuple[str, str] | None
) -> None:
    assert harness_entry(harness) == entry


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A host with the Copilot CLI, its old entry and one with more arguments."""
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    config = _config(("CoPilot ACP", "copilot --acp"), ("Review", "copilot --acp --model x"))
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(config))
    program = tmp_path / ("copilot.exe" if os.name == "nt" else "copilot")
    program.write_text("")
    for module in ("fork_acp_readiness", "fork_copilot_install"):
        monkeypatch.setattr(
            f"omnigent.onboarding.{module}.resolve_cli_binary", lambda *_a, **_k: str(program)
        )
    monkeypatch.setattr(copilot_cli_login, "copilot_program_login", lambda: "login")
    monkeypatch.setattr(
        "omnigent.onboarding.harness_install._harness_cli_version_string",
        lambda *_a, **_kw: "1.0.129",
    )
    return program


def test_a_host_advertises_the_built_in_once_and_still_starts_the_former_id(host: Path) -> None:
    states = harness_readiness.configured_harness_map()

    assert {k: v for k, v in states.items() if k.startswith("acp:")} == {
        "acp:copilot-cli": True,
        "acp:copilot-cli--review": True,
    }
    assert acp_start("acp:copilot-acp") == acp_start("acp:copilot-cli")
    assert acp_start("acp:copilot-acp").program == str(host)


def test_an_entry_with_other_arguments_gets_what_belongs_to_the_program(
    host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    variant = acp_auth.resolve_acp_agent("copilot-cli--review")
    assert variant is not None
    assert drives_copilot_cli(SimpleNamespace(_config=variant))

    monkeypatch.setattr(
        harness_report, "_program_version", lambda spec, _path: (True, spec.binary)
    )
    rows = {row.harness: row for row in harness_report._probe_all()}
    built_in, own = rows["acp:copilot-cli"], rows["acp:copilot-cli--review"]
    assert own.display == "Review"
    assert (own.installed_version, own.latest_source) == ("copilot", built_in.latest_source)
    assert harness_report.harness_install_key_for("acp:copilot-cli--review") == "acp:copilot-cli"


def test_the_hello_names_former_ids_and_an_older_host_names_none(host: Path) -> None:
    hello = frames.HostHelloFrame(version="1", frame_protocol_version=1, name="host")

    decoded = frames.decode_host_frame(frames.encode_host_frame(hello))
    assert getattr(decoded, FORMER_IDS) == {
        "copilot-acp": "copilot-cli",
        "review": "copilot-cli--review",
    }

    # An unreadable config keeps the host online.
    (host.parent / "config.yaml").write_text(
        "acp: {agents: [{name: x, command: y, omnigent_mcp: 1}]}"
    )
    decoded = frames.decode_host_frame(frames.encode_host_frame(hello))
    assert getattr(decoded, FORMER_IDS) == {}


def test_wrapping_the_reader_again_does_not_change_the_installed_one() -> None:
    """The patch guards call every factory once more, with upstream's own function."""
    acp_identity._agents(lambda _config=None: [], acp_auth)

    assert former_ids(_config(("CoPilot ACP", "copilot --acp"))) == {"copilot-acp": BUILT_IN}
