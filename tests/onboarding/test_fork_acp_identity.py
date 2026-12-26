"""Fork tests: an ACP entry is what its command starts (``omnigent/acp_builtin_agents.py``)."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from omnigent._fork import patches
from omnigent._fork.acp_identity import FORMER_IDS, former_ids
from omnigent.acp_builtin_agents import builtin_acp_harness
from omnigent.host import frames
from omnigent.inner.acp_copilot_policy_hook import drives_copilot_cli
from omnigent.onboarding import acp_auth, fork_copilot_install, harness_readiness, harness_report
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
        "/opt/gh/copilot --acp",
        '"C:/Program Files/gh/copilot.cmd" --acp',
        "'C:/Program Files/gh/Copilot.EXE' \"--acp\"",
        pytest.param(
            r"C:\Tools\copilot.cmd --acp",
            marks=pytest.mark.skipif(os.name != "nt", reason="backslashes are Windows paths"),
        ),
    ],
)
def test_the_built_ins_command_is_the_built_in_under_any_name(command: str) -> None:
    config = _config(("CoPilot ACP", command))

    (agent,) = acp_auth.acp_agents(config)

    assert (agent.slug, agent.name, agent.command) == (BUILT_IN, "CoPilot ACP", command)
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
        ([("Review", "copilot --acp --model x")], ["copilot-cli-review"]),
        ([("Copilot CLI fast", "copilot --acp --model x")], ["copilot-cli-fast"]),
        ([("Copilot CLI", "copilot --acp --model x")], ["copilot-cli-copilot-cli"]),
        (
            [("Old", "copilot --acp"), ("Review", "copilot --acp --model x")],
            ["copilot-cli", "copilot-cli-review"],
        ),
        # Another program cannot take an id of the built-in.
        ([("Copilot CLI", "other-agent --acp")], ["custom-copilot-cli"]),
        ([("Copilot CLI fast", "copilot-helper --acp")], ["custom-copilot-cli-fast"]),
        # Any other agent keeps the id of its name.
        ([("Coder", "coder acp"), ("Coder", "coder acp")], ["coder", "coder-2"]),
        ([("Broken", '"unbalanced')], ["broken"]),
        # A new id is cut to what the server accepts, and never repeats one.
        ([("a" * 60, "copilot --acp -s")], ["copilot-cli-" + "a" * 36]),
        (
            [("Copilot CLI x", "copilot --acp -s"), ("x", "copilot --acp -s")],
            ["copilot-cli-x", "copilot-cli-x-2"],
        ),
    ],
)
def test_the_command_decides_the_id(agents: list[tuple[str, str]], slugs: list[str]) -> None:
    assert _slugs(*agents) == slugs


@pytest.mark.parametrize(
    ("names", "kept"),
    [(("First", "Second"), "First"), (("First", "Copilot CLI"), "Copilot CLI")],
)
def test_entries_for_the_same_built_in_are_one(names: tuple[str, str], kept: str) -> None:
    config = _config(*((name, "copilot --acp") for name in names))

    assert [(a.slug, a.name) for a in acp_auth.acp_agents(config)] == [(BUILT_IN, kept)]
    for name in names:
        resolved = acp_auth.resolve_acp_agent(acp_auth.slugify(name), config)
        assert resolved is not None and resolved.name == kept


def test_a_former_id_never_names_another_agent() -> None:
    # "Copilot CLI" was this other program's id; it now means the built-in alone.
    config = _config(("Copilot CLI", "other-agent --acp"), ("Coder", "coder acp"))

    assert former_ids(config) == {}
    assert acp_auth.resolve_acp_agent("missing", config) is None
    resolved = acp_auth.resolve_acp_agent(BUILT_IN, config)
    assert resolved is None or resolved.command != "other-agent --acp"


@pytest.mark.parametrize(
    ("harness", "built_in"),
    [
        ("acp:copilot-cli", "acp:copilot-cli"),
        ("acp:copilot-cli-review", "acp:copilot-cli"),
        ("acp:copilot-client", None),
        ("acp:copilot-acp", None),
        ("acp", None),
        ("copilot", None),
        (None, None),
    ],
)
def test_an_id_names_its_built_in(harness: str | None, built_in: str | None) -> None:
    assert builtin_acp_harness(harness) == built_in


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
    monkeypatch.setattr(fork_copilot_install, "offers_copilot_cli", lambda: True)
    return program


def test_a_host_advertises_the_built_in_once_and_still_starts_the_former_id(host: Path) -> None:
    states = harness_readiness.configured_harness_map()

    assert {k: v for k, v in states.items() if k.startswith("acp:")} == {
        "acp:copilot-cli": True,
        "acp:copilot-cli-review": True,
    }
    assert acp_start("acp:copilot-acp") == acp_start("acp:copilot-cli")
    assert acp_start("acp:copilot-acp").program == str(host)


def test_an_entry_with_other_arguments_gets_what_belongs_to_the_program(
    host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    variant = acp_auth.resolve_acp_agent("copilot-cli-review")
    assert variant is not None
    assert drives_copilot_cli(SimpleNamespace(_config=variant))

    monkeypatch.setattr(
        harness_report, "_program_version", lambda spec, _path: (True, spec.binary)
    )
    rows = {row.harness: row for row in harness_report._probe_all()}
    built_in, own = rows["acp:copilot-cli"], rows["acp:copilot-cli-review"]
    assert own.display == "Review"
    assert (own.installed_version, own.latest_source) == ("copilot", built_in.latest_source)
    assert harness_report.harness_install_key_for("acp:copilot-cli-review") == "acp:copilot-cli"


def test_the_hello_names_former_ids_and_an_older_host_names_none(host: Path) -> None:
    hello = frames.HostHelloFrame(version="1", frame_protocol_version=1, name="host")

    decoded = frames.decode_host_frame(frames.encode_host_frame(hello))
    assert getattr(decoded, FORMER_IDS) == {
        "copilot-acp": "copilot-cli",
        "review": "copilot-cli-review",
    }

    # An unreadable config keeps the host online.
    (host.parent / "config.yaml").write_text(
        "acp: {agents: [{name: x, command: y, omnigent_mcp: 1}]}"
    )
    decoded = frames.decode_host_frame(frames.encode_host_frame(hello))
    assert getattr(decoded, FORMER_IDS) == {}
