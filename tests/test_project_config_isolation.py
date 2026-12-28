"""Private config directories for project-routed native sessions."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from omnigent.inner.windows_links import link_entry
from omnigent.native.windows_bridge_cleanup import remove_tree
from omnigent.project_config_isolation import (
    claude_config_dir_env,
    drop_codex_credential_files,
    prepare_claude_config_dir,
)
from omnigent.project_connections import (
    ambient_credentials_to_strip,
    routing_label,
    split_routing_label,
)


def _user_claude_dir(root: Path) -> Path:
    source = root / "user-claude"
    (source / "commands").mkdir(parents=True)
    (source / "commands" / "review.md").write_text("review", encoding="utf-8")
    (source / "plugins").mkdir()
    (source / "plugins" / "installed.json").write_text("{}", encoding="utf-8")
    (source / "CLAUDE.md").write_text("be brief", encoding="utf-8")
    (source / ".credentials.json").write_text('{"token": "user-login"}', encoding="utf-8")
    (source / "settings.json").write_text(
        json.dumps(
            {
                "permissions": {"allow": ["Bash(git status)"]},
                "apiKeyHelper": "print-key",
                "env": {
                    "ANTHROPIC_AUTH_TOKEN": "t",
                    "ANTHROPIC_BASE_URL": "https://gateway.example.com",
                    "CLAUDE_CODE_USE_BEDROCK": "1",
                    "FEATURE": "on",
                },
            }
        ),
        encoding="utf-8",
    )
    (source / ".claude.json").write_text(
        json.dumps({"mcpServers": {"docs": {"command": "x"}}, "oauthAccount": {"email": "a"}}),
        encoding="utf-8",
    )
    return source


def test_isolated_claude_dir_carries_settings_and_never_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _user_claude_dir(tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(source))
    target = prepare_claude_config_dir(tmp_path / "private", source)

    assert (target / "CLAUDE.md").read_text(encoding="utf-8") == "be brief"
    assert (target / "commands" / "review.md").is_file()
    assert (target / "plugins" / "installed.json").is_file()
    settings = json.loads((target / "settings.json").read_text(encoding="utf-8"))
    assert settings == {"permissions": {"allow": ["Bash(git status)"]}, "env": {"FEATURE": "on"}}
    assert json.loads((target / ".claude.json").read_text(encoding="utf-8")) == {
        "mcpServers": {"docs": {"command": "x"}}
    }
    assert not (target / ".credentials.json").exists()


def test_refreshing_keeps_the_state_claude_wrote_in_the_private_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _user_claude_dir(tmp_path)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(source))
    target = prepare_claude_config_dir(tmp_path / "private", source)
    state = {"mcpServers": {"docs": {"command": "x"}}, "hasCompletedOnboarding": True}
    (target / ".claude.json").write_text(json.dumps(state), encoding="utf-8")

    prepare_claude_config_dir(target, source)

    assert json.loads((target / ".claude.json").read_text(encoding="utf-8")) == state


def test_a_second_launch_replaces_read_only_files(tmp_path: Path) -> None:
    source = _user_claude_dir(tmp_path)
    git_object = source / "skills" / ".git" / "objects" / "af75"
    git_object.parent.mkdir(parents=True)
    git_object.write_text("object", encoding="utf-8")
    git_object.chmod(0o444)
    target = prepare_claude_config_dir(tmp_path / "private", source)
    git_object.chmod(0o644)
    git_object.write_text("changed", encoding="utf-8")
    git_object.chmod(0o444)

    prepare_claude_config_dir(target, source)

    copied = target / "skills" / ".git" / "objects" / "af75"
    assert copied.read_text(encoding="utf-8") == "changed"


def test_a_relaunch_never_writes_through_a_link_to_an_outside_file(tmp_path: Path) -> None:
    source = _user_claude_dir(tmp_path)
    target = prepare_claude_config_dir(tmp_path / "private", source)
    outside = tmp_path / "outside.md"
    outside.write_text("mine", encoding="utf-8")
    outside.chmod(0o444)
    copied = target / "commands" / "review.md"
    copied.unlink()
    copied.hardlink_to(outside)

    prepare_claude_config_dir(target, source)

    assert outside.read_text(encoding="utf-8") == "mine"
    assert copied.read_text(encoding="utf-8") == "review"


def test_a_relaunch_never_writes_through_a_swapped_folder_or_settings_file(
    tmp_path: Path,
) -> None:
    source, target, outside = tmp_path / "source", tmp_path / "private", tmp_path / "outside"
    (source / "commands").mkdir(parents=True)
    (source / "commands" / "a.md").write_text("mine")
    (source / "agents" / "team").mkdir(parents=True)
    (source / "agents" / "team" / "b.md").write_text("mine")
    (source / "settings.json").write_text('{"model": "x"}')
    outside.mkdir()
    (outside / "settings.json").write_text("other")
    prepare_claude_config_dir(target, source)

    for folder in ("commands", "agents/team"):
        shutil.rmtree(target / folder)
        assert link_entry(target / folder, outside)
    (target / "settings.json").unlink()
    (target / "settings.json").hardlink_to(outside / "settings.json")
    prepare_claude_config_dir(target, source)

    assert [path.name for path in outside.iterdir()] == ["settings.json"]
    assert (outside / "settings.json").read_text() == "other"
    assert (target / "commands" / "a.md").read_text() == "mine"
    assert (target / "agents" / "team" / "b.md").read_text() == "mine"
    assert json.loads((target / "settings.json").read_text()) == {"model": "x"}


def test_a_file_that_disappears_during_the_copy_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _user_claude_dir(tmp_path)
    leftover = source / "plugins" / "installed.json.tmp"
    leftover.write_text("{}", encoding="utf-8")
    copy2 = shutil.copy2

    def another_session_finishes(src: str, dst: str) -> str:
        if Path(src) == leftover:
            leftover.unlink()
        return copy2(src, dst)

    monkeypatch.setattr("omnigent.project_config_isolation.shutil.copy2", another_session_finishes)
    target = prepare_claude_config_dir(tmp_path / "private", source)

    assert sorted(p.name for p in (target / "plugins").iterdir()) == ["installed.json"]


def test_nested_folders_are_carried_as_independent_copies(tmp_path: Path) -> None:
    source = _user_claude_dir(tmp_path)
    carried = {
        name: f"user {name}"
        for name in (
            "plugins/cache/market/plugin/1.0.0/skills/audit/SKILL.md",
            "plugins/cache/market/plugin/1.0.0/plugin.json",
            "plugins/marketplaces/market/.git/HEAD",
            "skills/audit/references/deep/notes.md",
            "agents/reviewer.md",
        )
    }
    credentials = (
        "plugins/cache/market/plugin/1.0.0/.credentials.json",
        "skills/audit/references/credentials.json",
    )
    for name in (*carried, *credentials):
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text(f"user {name}", encoding="utf-8")
    # The first launch must still fill a folder whose read-only mode it carries over.
    read_only = source / "skills" / "audit" / "references"
    read_only.chmod(0o555)
    try:
        target = prepare_claude_config_dir(tmp_path / "private", source)
    finally:
        for folder in (read_only, tmp_path / "private" / read_only.relative_to(source)):
            if folder.exists():
                folder.chmod(0o755)

    assert {name: (target / name).read_text(encoding="utf-8") for name in carried} == carried
    assert not [name for name in credentials if (target / name).exists()]

    for name in carried:
        with (target / name).open("r+", encoding="utf-8") as rewritten:
            rewritten.write("SESSION")
    assert {name: (source / name).read_text(encoding="utf-8") for name in carried} == carried
    remove_tree(target)
    assert not target.exists()
    assert {name: (source / name).read_text(encoding="utf-8") for name in carried} == carried


def test_a_nested_file_that_cannot_be_copied_stops_the_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _user_claude_dir(tmp_path)
    locked = source / "plugins" / "cache" / "plugin" / "locked.md"
    locked.parent.mkdir(parents=True)
    locked.write_text("held", encoding="utf-8")
    copy2 = shutil.copy2

    def refuse_locked(src: str, dst: str) -> str:
        if Path(src) == locked:
            raise PermissionError(f"{src} is held open")
        return copy2(src, dst)

    monkeypatch.setattr("omnigent.project_config_isolation.shutil.copy2", refuse_locked)
    with pytest.raises(OSError, match="held open"):
        prepare_claude_config_dir(tmp_path / "private", source)


def test_a_relaunch_removes_what_the_user_deleted_and_keeps_the_sessions_files(
    tmp_path: Path,
) -> None:
    source = _user_claude_dir(tmp_path)
    for name in ("agents/reviewer.md", "skills/audit/SKILL.md", "skills/keep/SKILL.md"):
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text("mine", encoding="utf-8")
    target = prepare_claude_config_dir(tmp_path / "private", source)
    # What the session writes itself, also inside carried folders.
    session_files = (
        "history.jsonl",
        ".credentials.json",
        "projects/p/transcript.jsonl",
        "commands/from-session.md",
        "plugins/cache/entry.json",
    )
    for name in session_files:
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        (target / name).write_text("session", encoding="utf-8")

    for name in ("commands", "agents", "skills/audit"):
        shutil.rmtree(source / name)
    for name in ("plugins/installed.json", "CLAUDE.md", "settings.json"):
        (source / name).unlink()
    prepare_claude_config_dir(target, source)

    for name in ("commands/review.md", "agents", "skills/audit", "plugins/installed.json"):
        assert not (target / name).exists(), name
    assert not (target / "CLAUDE.md").exists()
    assert not (target / "settings.json").exists()
    assert (target / "skills" / "keep" / "SKILL.md").is_file()
    for name in session_files:
        assert (target / name).read_text(encoding="utf-8") == "session", name


def test_settings_the_session_wrote_itself_stay(tmp_path: Path) -> None:
    target = prepare_claude_config_dir(tmp_path / "private", tmp_path / "absent")
    (target / "settings.json").write_text("{}", encoding="utf-8")

    prepare_claude_config_dir(target, tmp_path / "absent")

    assert (target / "settings.json").is_file()


def test_removing_a_deleted_entry_never_leaves_the_private_dir(tmp_path: Path) -> None:
    source = _user_claude_dir(tmp_path)
    target = prepare_claude_config_dir(tmp_path / "private", source)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "review.md").write_text("mine", encoding="utf-8")
    # The session swapped a carried folder for a link and edited the list of copies.
    shutil.rmtree(target / "commands")
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside), str(target / "commands"))
    else:
        (target / "commands").symlink_to(outside, target_is_directory=True)
    listing = target / ".omnigent-carried.json"
    carried = json.loads(listing.read_text(encoding="utf-8"))
    carried["files"] += [
        "../outside/review.md",
        "commands/../../outside/review.md",
        str(outside / "review.md"),
    ]
    listing.write_text(json.dumps(carried), encoding="utf-8")
    shutil.rmtree(source / "commands")

    prepare_claude_config_dir(target, source)

    assert (outside / "review.md").read_text(encoding="utf-8") == "mine"


def test_missing_user_config_gives_an_empty_private_dir(tmp_path: Path) -> None:
    target = prepare_claude_config_dir(tmp_path / "private", tmp_path / "absent")
    assert target.is_dir()
    assert list(target.iterdir()) == []


def test_env_points_claude_at_a_dir_under_the_bridge(tmp_path: Path) -> None:
    env = claude_config_dir_env(tmp_path / "bridge", tmp_path / "absent")
    assert Path(env["CLAUDE_CONFIG_DIR"]) == tmp_path / "bridge" / "claude-config"
    assert Path(env["CLAUDE_CONFIG_DIR"]).is_dir()


def test_codex_credential_links_are_dropped_without_touching_the_source(tmp_path: Path) -> None:
    source = tmp_path / "user-codex"
    source.mkdir()
    (source / "auth.json").write_text("{}", encoding="utf-8")
    home = tmp_path / "session-home"
    home.mkdir()
    (home / "config.toml").write_text("model = 'm'", encoding="utf-8")
    (home / "auth.json").hardlink_to(source / "auth.json")

    drop_codex_credential_files(home)

    assert not (home / "auth.json").exists()
    assert (home / "config.toml").is_file()
    assert (source / "auth.json").is_file()
    drop_codex_credential_files(home)  # a second start finds nothing to drop


def test_routing_label_round_trips_and_still_strips_credentials() -> None:
    assert split_routing_label(routing_label("claude")) == ("claude", True)
    assert split_routing_label("codex") == ("codex", False)
    assert split_routing_label("gemini+isolated") == (None, False)
    assert split_routing_label(None) == (None, False)
    assert "ANTHROPIC_API_KEY" in ambient_credentials_to_strip("claude+isolated")
    assert "OPENAI_API_KEY" in ambient_credentials_to_strip("codex")
    assert ambient_credentials_to_strip("unknown") == ()


def test_routed_sessions_drop_ambient_endpoint_and_provider_switches() -> None:
    claude = ambient_credentials_to_strip("claude+isolated")
    assert {"ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"} <= set(
        claude
    )
    assert "OPENAI_BASE_URL" in ambient_credentials_to_strip("codex")
