"""Fork tests: the Settings form's writer for the host's ACP agents."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from filelock import FileLock, Timeout

from omnigent import cli_config
from omnigent._fork import patches
from omnigent.onboarding import acp_auth, fork_acp_agents
from omnigent.onboarding.fork_acp_agents import (
    AcpAgentForm,
    AcpAgentRefused,
    delete_acp_agent,
    listed_acp_agents,
    save_acp_agent,
)

patches.install()

_GOOSE = {"name": "Goose", "command": "goose acp", "omnigent_mcp": False, "nickname": "honk"}
_HALF = {"name": "half written"}


@pytest.fixture
def config_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    return tmp_path / "config.yaml"


def _write(path: Path, *rows: object, **block: object) -> None:
    config = {"server": "https://omnigent.example", "acp": {**block, "agents": list(rows)}}
    path.write_text(yaml.safe_dump(config), encoding="utf-8")


def _read(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_adding_changing_and_deleting_keeps_what_the_form_does_not_understand(
    config_path: Path,
) -> None:
    _write(config_path, _GOOSE, _HALF, "not a row", later_key=1)

    added = save_acp_agent(
        None, AcpAgentForm("Gemini CLI", " gemini --acp ", "pro", ("GEMINI_API_KEY",))
    )

    assert [agent["id"] for agent in added] == ["goose", "gemini-cli"]
    gemini = {
        "name": "Gemini CLI",
        "command": "gemini --acp",
        "model": "pro",
        "env_passthrough": ["GEMINI_API_KEY"],
    }
    assert _read(config_path) == {
        "server": "https://omnigent.example",
        "acp": {"later_key": 1, "agents": [_GOOSE, _HALF, "not a row", gemini]},
    }

    # An edit keeps the name, so the id; a cleared model leaves no key behind.
    save_acp_agent("goose", AcpAgentForm("Honker", "goose acp --fast", None, ("GOOSE_KEY",)))
    delete_acp_agent("gemini-cli")

    assert _read(config_path)["acp"]["agents"] == [
        {**_GOOSE, "command": "goose acp --fast", "env_passthrough": ["GOOSE_KEY"]},
        _HALF,
        "not a row",
    ]


def test_the_built_in_copilot_is_listed_read_only(config_path: Path) -> None:
    _write(config_path, {"name": "Copilot", "command": "copilot --acp"}, _GOOSE)

    assert [(agent["id"], agent["editable"]) for agent in listed_acp_agents()] == [
        ("copilot-cli", False),
        ("goose", True),
    ]
    with pytest.raises(AcpAgentRefused, match="Harnesses"):
        delete_acp_agent("copilot-cli")


@pytest.mark.parametrize(
    ("agent_id", "form", "message"),
    [
        (None, AcpAgentForm("goose", "goose2 acp"), "already"),
        (None, AcpAgentForm(" ", "goose acp"), "name"),
        (None, AcpAgentForm("x" * 49, "goose acp"), "shorter"),
        (None, AcpAgentForm("Other", " "), "command"),
        (None, AcpAgentForm("Other", 'other "--acp'), "command"),
        (None, AcpAgentForm("Other", "other\0 --acp"), "command"),
        (None, AcpAgentForm("Other", "other", None, ("KEY=value",)), "names"),
        (None, AcpAgentForm("Other", "other", None, ("sk-abc123",)), "names"),
        (None, AcpAgentForm("Mine", "copilot --acp"), "Copilot"),
        # Under a built-in's name, another program stops the built-in agent from starting.
        (None, AcpAgentForm("Copilot CLI", "npx -y @github/copilot --acp"), "built-in"),
        # The command would give the entry Copilot's id, and its sessions would lose it.
        ("goose", AcpAgentForm("Goose", "copilot --acp"), "another id"),
        ("gone", AcpAgentForm("Gone", "gone acp"), "Reload"),
    ],
)
def test_a_refused_change_leaves_the_file_as_it_is(
    config_path: Path, agent_id: str | None, form: AcpAgentForm, message: str
) -> None:
    _write(config_path, {"name": "Goose", "command": "goose acp"}, _HALF)
    before = config_path.read_bytes()

    with pytest.raises(AcpAgentRefused, match=message):
        save_acp_agent(agent_id, form)

    assert config_path.read_bytes() == before


def test_deleting_the_first_of_two_names_is_refused(config_path: Path) -> None:
    # The second is ``goose-2`` only while the first is there.
    _write(config_path, _GOOSE, {"name": "Goose", "command": "goose2 acp"})

    with pytest.raises(AcpAgentRefused, match="same name"):
        delete_acp_agent("goose")

    assert [agent["id"] for agent in delete_acp_agent("goose-2")] == ["goose"]


def test_a_name_that_takes_the_id_of_a_numbered_agent_is_refused(config_path: Path) -> None:
    # The second Goose runs as ``goose-2``.
    _write(config_path, _GOOSE, {"name": "Goose", "command": "goose2 acp"})

    with pytest.raises(AcpAgentRefused, match='id "goose-2"'):
        save_acp_agent(None, AcpAgentForm("Goose 2", "goose3 acp"))


@pytest.mark.parametrize(
    ("row", "setting"),
    [
        ({"env_passthrough": ["XAI_API_KEY=sk-secret"]}, "env_passthrough"),
        ({"env_passthrough": "sk-secret=="}, "env_passthrough"),
        ({"omnigent_mcp": "sk-secret"}, "omnigent_mcp"),
    ],
)
def test_an_unreadable_setting_is_named_without_its_value(
    config_path: Path, row: dict[str, object], setting: str
) -> None:
    _write(config_path, _GOOSE, {"name": "Grok Build", "command": "grok agent stdio", **row})

    with pytest.raises(AcpAgentRefused) as refused:
        listed_acp_agents()

    assert '"Grok Build"' in str(refused.value)
    assert setting in str(refused.value)
    assert "sk-secret" not in str(refused.value)
    # The reader's own message is what other callers log.
    with pytest.raises(ValueError) as unread:
        acp_auth.acp_agents()
    assert "sk-secret" not in str(unread.value)


def test_a_model_that_is_not_text_stays_until_one_is_entered(config_path: Path) -> None:
    _write(config_path, {"name": "Goose", "command": "goose acp", "model": 5.3})

    save_acp_agent("goose", AcpAgentForm("Goose", "goose acp --fast"))
    assert _read(config_path)["acp"]["agents"][0]["model"] == 5.3

    save_acp_agent("goose", AcpAgentForm("Goose", "goose acp", "fast"))
    assert _read(config_path)["acp"]["agents"][0]["model"] == "fast"


def test_an_unquoted_path_with_a_space_is_refused_at_once(
    config_path: Path, tmp_path: Path
) -> None:
    program = tmp_path / "Program Files" / "agent.exe"
    program.parent.mkdir()
    program.write_bytes(b"")
    program.chmod(0o755)

    with pytest.raises(AcpAgentRefused, match="in quotes"):
        save_acp_agent(None, AcpAgentForm("Mine", f"{program} --acp"))

    added = save_acp_agent(None, AcpAgentForm("Mine", f'"{program}" --acp'))
    assert [agent["id"] for agent in added] == ["mine"]


@pytest.mark.parametrize("text", ["- goose acp\n", "goose\n"])
def test_a_config_that_holds_no_settings_is_refused(config_path: Path, text: str) -> None:
    config_path.write_text(text, encoding="utf-8")

    with pytest.raises(AcpAgentRefused, match=r"config\.yaml"):
        listed_acp_agents()


def test_a_file_another_program_holds_is_reported_in_words(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _held(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("[WinError 32] used by another process")

    monkeypatch.setattr(fork_acp_agents, "save_global_config", _held)

    with pytest.raises(AcpAgentRefused, match="another program"):
        save_acp_agent(None, AcpAgentForm("Other", "other acp"))


@pytest.mark.parametrize(
    "text",
    [
        "acp: {agents: {goose: goose acp}}\n",
        "acp: goose\n",
        "acp: [unclosed\n",
        "acp: {agents: [{name: Goose, command: goose acp, omnigent_mcp: 'yes'}]}\n",
    ],
)
def test_a_config_the_form_cannot_read_is_not_written(config_path: Path, text: str) -> None:
    config_path.write_text(text, encoding="utf-8")

    with pytest.raises(AcpAgentRefused, match=r"config\.yaml"):
        save_acp_agent(None, AcpAgentForm("Other", "other acp"))

    assert config_path.read_text(encoding="utf-8") == text


def test_a_save_waits_for_omni_setup_and_says_so(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fork_acp_agents, "_LOCK_TIMEOUT_S", 0.1)

    with FileLock(f"{config_path}.acp.lock"), pytest.raises(AcpAgentRefused, match="omni setup"):
        save_acp_agent(None, AcpAgentForm("Other", "other acp"))


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("_add_acp_agent", ()),
        ("_import_openclaw_agents", ()),
        ("_manage_acp_agent", ("goose",)),
    ],
)
def test_omni_setup_takes_the_same_lock(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, arguments: tuple[str, ...]
) -> None:
    held: list[bool] = []

    def _record(*_args: object, **_kwargs: object) -> None:
        try:
            with FileLock(f"{config_path}.acp.lock", timeout=0):
                held.append(False)
        except Timeout:
            held.append(True)

    # The first thing each asks for, after which it returns.
    monkeypatch.setattr(cli_config, "_print_acp_examples", _record)
    monkeypatch.setattr(cli_config, "_choose_openclaw_source", _record)
    monkeypatch.setattr("omnigent.onboarding.acp_auth.acp_agents", lambda: _record() or [])
    monkeypatch.setattr("omnigent.onboarding.interactive.prompt_text", lambda *a, **k: "")

    getattr(cli_config, name)(*arguments)

    assert held == [True]
