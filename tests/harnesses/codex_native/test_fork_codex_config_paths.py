"""A private Codex home finds the files that the person's configuration names."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

import pytest

from omnigent.harnesses.codex_native.launch_args import materialize_codex_config_profile
from omnigent.inner import codex_executor
from omnigent.inner.codex_config_files import missing_config_files

_CATALOG = 'model_catalog_json = "catalog.json"\n'


@pytest.fixture
def homes(tmp_path: Path) -> tuple[Path, Path]:
    """The person's home with a model catalog, and an empty private home."""
    person, private = tmp_path / "person", tmp_path / "private"
    person.mkdir()
    private.mkdir()
    (person / "catalog.json").write_text("{}", encoding="utf-8")
    return person, private


def _fill(private: Path, person: Path, **options: Any) -> dict[str, Any]:
    codex_executor._populate_codex_home_config(private, person, **options)
    return _read(private)


def _read(home: Path) -> dict[str, Any]:
    return tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))


def test_relative_paths_point_to_the_persons_folder(homes: tuple[Path, Path]) -> None:
    person, private = homes
    elsewhere = str(person.parent / "elsewhere.md")
    text = (
        f"{_CATALOG}model_instructions_file = '{elsewhere}'\n"
        'experimental_compact_prompt_file = "~/compact.md"\nlog_dir = "log"\nnotify = ["a.py"]\n'
        '[agents.reviewer]\nconfig_file = "./agents/reviewer.toml"\n'
        '[sandbox_workspace_write]\nwritable_roots = ["shared"]\n'
        '[[skills.config]]\npath = "skills/one"\n'
        '[mcp_servers.tool]\ncommand = "tool"\ncwd = "work"\n'
    )
    (person / "config.toml").write_text(text, encoding="utf-8")

    config = _fill(private, person)

    assert config["model_catalog_json"] == str(person / "catalog.json")
    assert config["log_dir"] == str(person / "log")
    assert config["agents"]["reviewer"]["config_file"] == str(person / "agents" / "reviewer.toml")
    assert config["sandbox_workspace_write"]["writable_roots"] == [str(person / "shared")]
    assert config["skills"]["config"] == [{"path": str(person / "skills" / "one")}]
    assert config["model_instructions_file"] == elsewhere
    # Codex does not resolve these against its home.
    assert config["notify"] == ["a.py"]
    assert config["mcp_servers"]["tool"] == {"command": "tool", "cwd": "work"}
    assert (person / "config.toml").read_text(encoding="utf-8") == text


_DOTTED_AND_SPLIT = {
    "dotted keys": """
        sandbox_workspace_write.network_access = true
        sandbox_workspace_write.exclude_slash_tmp = true
        sandbox_mode = "read-only"
        approval_policy = "never"
        agents.one.description = "first"
        agents.two.description = "second"
        model = "m"
        [model_providers.own]
        auth.command = "login"
        auth.args = ["--räksmörgås"]
        wire_api = "responses"
    """,
    "split tables": """
        [[skills.config]]
        name = "one"
        enabled = false
        [tui]
        animations = false
        [[skills.config]]
        name = "two"
        enabled = true
    """,
}


@pytest.mark.parametrize("relative", [True, False], ids=["relative path", "no relative path"])
@pytest.mark.parametrize("text", _DOTTED_AND_SPLIT.values(), ids=_DOTTED_AND_SPLIT)
def test_no_other_setting_is_lost(homes: tuple[Path, Path], text: str, relative: bool) -> None:
    """tomlkit drops settings beside dotted keys, and refuses split tables, in an edited file."""
    person, private = homes
    text = (_CATALOG if relative else "") + text
    (person / "config.toml").write_text(text, encoding="utf-8")

    config = _fill(private, person)

    expected = tomllib.loads(text)
    if relative:
        expected["model_catalog_json"] = str(person / "catalog.json")
    assert config == expected


def test_a_file_with_a_byte_order_mark_is_read(homes: tuple[Path, Path]) -> None:
    person, private = homes
    (person / "config.toml").write_text(_CATALOG, encoding="utf-8-sig")

    assert _fill(private, person) == {"model_catalog_json": str(person / "catalog.json")}

    (person / "catalog.json").unlink()
    [named] = missing_config_files(person, person)
    assert named.startswith("model_catalog_json names a missing file")


def test_a_copy_without_relative_paths_stays_as_it_is(homes: tuple[Path, Path]) -> None:
    person, private = homes
    text = (
        'model   =  "m" # mine\nlog_dir = "~/log"\n'
        '[sandbox_workspace_write]\nwritable_roots = ["/shared"]\n'
    )
    (person / "config.toml").write_text(text, encoding="utf-8")

    _fill(private, person)

    assert (private / "config.toml").read_text(encoding="utf-8") == text


def test_a_home_from_before_is_corrected_when_the_session_resumes(
    homes: tuple[Path, Path],
) -> None:
    person, private = homes
    (person / "config.toml").write_text(_CATALOG, encoding="utf-8")
    (private / "config.toml").write_text(f'{_CATALOG}model = "mine"\n', encoding="utf-8")

    config = _fill(private, person)

    assert config == {"model_catalog_json": str(person / "catalog.json"), "model": "mine"}


@pytest.mark.parametrize("corrected", [_CATALOG, ""], ids=["other file", "setting removed"])
def test_a_session_takes_over_a_corrected_path(homes: tuple[Path, Path], corrected: str) -> None:
    """The copy of the first start would otherwise name the missing file for ever."""
    person, private = homes
    (person / "config.toml").write_text('model_catalog_json = "gone.json"\n', encoding="utf-8")
    assert _fill(private, person)["model_catalog_json"] == str(person / "gone.json")

    (person / "config.toml").write_text(corrected, encoding="utf-8")

    expected = {"model_catalog_json": str(person / "catalog.json")} if corrected else {}
    assert _fill(private, person) == expected


def test_the_minimal_configuration_points_to_the_persons_folder_too(
    homes: tuple[Path, Path],
) -> None:
    person, private = homes
    text = f'{_CATALOG}[model_providers.own.auth]\ncommand = "login"\ncwd = "bin"\n'
    (person / "config.toml").write_text(text, encoding="utf-8")

    config = _fill(private, person, minimal_config=True)

    auth = {"command": "login", "cwd": str(person / "bin")}
    assert config == {"model_providers": {"own": {"auth": auth}}}


def test_a_profile_can_be_switched_on_a_corrected_home(homes: tuple[Path, Path]) -> None:
    """The record of the profile keeps the paths of the start before."""
    person, private = homes
    (person / "config.toml").write_text(_CATALOG, encoding="utf-8")
    (person / "fast.config.toml").write_text('model = "fast"\n', encoding="utf-8")
    (private / "config.toml").write_text(_CATALOG, encoding="utf-8")
    materialize_codex_config_profile(private, person, "fast", codex_version=None)

    _fill(private, person)
    materialize_codex_config_profile(private, person, None, codex_version=None)

    assert _read(private) == {"model_catalog_json": str(person / "catalog.json")}


@pytest.mark.parametrize("text", [None, "model = \n"], ids=["no file", "broken"])
def test_an_unreadable_configuration_is_left_to_codex(
    homes: tuple[Path, Path], text: str | None
) -> None:
    person, private = homes
    if text is not None:
        (private / "config.toml").write_text(text, encoding="utf-8")

    codex_executor._populate_codex_home_config(private, person)

    path = private / "config.toml"
    assert (path.read_text(encoding="utf-8") if path.exists() else None) == text


@pytest.mark.parametrize("trusted", [True, False])
def test_missing_files_are_named_with_their_setting(tmp_path: Path, trusted: bool) -> None:
    home, project = tmp_path / "home", tmp_path / "outer" / "project"
    work = project / "src"
    for folder in (home, work, project / ".git", project / ".codex", tmp_path / "outer/.codex"):
        folder.mkdir(parents=True)
    trust = f'[projects.{json.dumps(str(project))}]\ntrust_level = "trusted"\n'
    text = _CATALOG + (trust if trusted else "")
    (home / "config.toml").write_text(text, encoding="utf-8")
    repository = project / ".codex" / "config.toml"
    repository.write_text('model_instructions_file = "rules.md"\n', encoding="utf-8")
    # Codex reads no folder above the repository.
    (tmp_path / "outer" / ".codex" / "config.toml").write_text(_CATALOG, encoding="utf-8")

    persons = f"model_catalog_json names a missing file: {home / 'catalog.json'}"
    # Codex does not read the configuration of a repository without trust.
    repositorys = (
        f"model_instructions_file names a missing file: {project / '.codex' / 'rules.md'} "
        f"(in {repository})"
    )
    assert missing_config_files(home, work) == [persons, *([repositorys] if trusted else [])]

    (home / "catalog.json").touch()
    (project / ".codex" / "rules.md").touch()
    assert missing_config_files(home, work) == []
