"""Claude plugin commands reach Pi as one generated extension on Windows.

The wrappers are applied explicitly, so the checks run on any platform.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from omnigent._fork import patches
from omnigent.inner import pi_claude_plugins as module
from omnigent.inner import pi_plugin_commands_windows as windows_commands
from omnigent.server.feature_flags import FEATURES_ENV_VAR


def _original(attr: str):
    value = getattr(module, attr)
    return getattr(value, "__fork_original__", value)


@pytest.fixture
def bridge(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """The bridge with the Windows wrappers applied and one enabled plugin installed."""
    claude = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    monkeypatch.setenv(FEATURES_ENV_VAR, "pi_claude_plugins")
    write = windows_commands.wrap_write_command(module, _original("_write_command"))
    monkeypatch.setattr(module, "_write_command", write)
    add = windows_commands.wrap_add_claude_plugin_resources(
        module, _original("add_claude_plugin_resources")
    )

    def install(key: str, files: dict[str, str]) -> Path:
        name, _, marketplace = key.partition("@")
        root = claude / "plugins" / "cache" / marketplace / name / "1.0.0"
        for relative, content in files.items():
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_bytes(content.encode())
        installed_path = claude / "plugins" / "installed_plugins.json"
        installed = json.loads(installed_path.read_text()) if installed_path.exists() else {}
        installed.setdefault("plugins", {})[key] = [{"installPath": str(root)}]
        installed_path.parent.mkdir(parents=True, exist_ok=True)
        installed_path.write_text(json.dumps(installed), encoding="utf-8")
        settings_path = claude / "settings.json"
        settings = json.loads(settings_path.read_text()) if settings_path.exists() else {}
        settings.setdefault("enabledPlugins", {})[key] = True
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        return root.resolve()

    return install, add


def _commands(managed: Path) -> list[dict[str, str]]:
    source = (
        (managed / module.PI_CLAUDE_PLUGIN_RESOURCES_DIR / "command-extension")
        .joinpath(windows_commands.EXTENSION_FILE)
        .read_text(encoding="utf-8")
    )
    start = source.index("const COMMANDS = ") + len("const COMMANDS = ")
    return json.loads(source[start : source.index(";\n\nfunction parseArgs")])


def test_commands_keep_their_exact_names_and_load_through_an_extension(
    bridge, tmp_path: Path
) -> None:
    """``plugin:command`` names survive, and Pi gets an extension, not prompt files."""
    install, add = bridge
    root = install(
        "dp@market",
        {
            "commands/review.md": "---\ndescription: Review code\nargument-hint: <file>\n---\n"
            "Review $1 from ${CLAUDE_PLUGIN_ROOT}\n",
            "commands/sub/deep.md": "Deep $ARGUMENTS\nsecond line\n",
            "commands/old.md": "---\nname: renamed\n---\nBody\n",
        },
    )
    managed = tmp_path / "managed"

    result = add({}, managed)

    commands = {command["name"]: command for command in _commands(managed)}
    assert sorted(commands) == ["dp:renamed", "dp:review", "dp:sub:deep"]
    assert commands["dp:review"]["description"] == "<file> Review code"
    assert commands["dp:review"]["body"] == f"Review $1 from {root}\n"
    assert commands["dp:sub:deep"]["description"] == "Deep $ARGUMENTS"
    extension = managed / module.PI_CLAUDE_PLUGIN_RESOURCES_DIR / "command-extension"
    assert result["extensions"] == [str(extension / windows_commands.EXTENSION_FILE)]
    assert "prompts" not in result


def test_user_prompts_setting_is_kept_and_stale_commands_are_dropped(
    bridge, tmp_path: Path
) -> None:
    """Only the generated prompts entry is removed, and each launch starts clean."""
    install, add = bridge
    install("dp@market", {"commands/go.md": "Go\n"})
    managed = tmp_path / "managed"
    user_prompts = [str(tmp_path / "mine")]

    result = add({"prompts": user_prompts, "extensions": ["mine.js"]}, managed)

    assert result["prompts"] == user_prompts
    assert result["extensions"][0] == "mine.js"
    assert len(result["extensions"]) == 2

    (tmp_path / "claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"dp@market": False}}), encoding="utf-8"
    )
    assert add({}, managed) == {}
    assert not (managed / module.PI_CLAUDE_PLUGIN_RESOURCES_DIR).exists()


def test_first_marketplace_wins_a_duplicate_command(bridge, tmp_path: Path) -> None:
    install, add = bridge
    install("dp@first", {"commands/go.md": "FIRST\n"})
    install("dp@second", {"commands/go.md": "SECOND\n"})
    managed = tmp_path / "managed"

    add({}, managed)

    assert [(c["name"], c["body"]) for c in _commands(managed)] == [("dp:go", "FIRST\n")]


def test_plugin_without_commands_adds_no_extension(bridge, tmp_path: Path) -> None:
    install, add = bridge
    install("dp@market", {"skills/s/SKILL.md": "---\nname: s\ndescription: d\n---\nBody\n"})

    result = add({}, tmp_path / "managed")

    assert "extensions" not in result
    assert not (tmp_path / "managed" / "claude-plugins" / "command-extension").exists()


def test_description_falls_back_to_a_truncated_first_line() -> None:
    long_line = "x" * 80
    assert windows_commands.command_description({}, f"\n{long_line}\nmore") == "x" * 60 + "..."
    assert windows_commands.command_description({}, "") == ""


def test_build_extension_without_records_is_none(tmp_path: Path) -> None:
    assert windows_commands.build_extension(tmp_path) is None


def test_wrappers_apply_only_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """POSIX keeps upstream's prompt files: the installed wrapper calls the original there."""
    by_attr = {patch.attr: patch for patch in patches.patches_for(module.__name__)}
    calls: list[tuple[object, ...]] = []

    def original(*args: object) -> str:
        calls.append(args)
        return "original"

    for attr in ("_write_command", "add_claude_plugin_resources"):
        calls.clear()
        wrapper = by_attr[attr].factory(original, module)
        assert wrapper is not original
        monkeypatch.setattr("omnigent._platform.IS_WINDOWS", False)
        assert wrapper("a", "b") == "original"
        assert calls == [("a", "b")]


_NODE_DRIVER = """\
import extension from "./extension.mjs";
const handlers = {};
const sent = [];
extension({
  registerCommand: (name, options) => { handlers[name] = options; },
  sendUserMessage: async (text, options) => { sent.push([text, options ?? null]); },
});
const names = Object.keys(handlers);
await handlers["dp:go"].handler('one "two words" three', { isIdle: () => true });
await handlers["dp:go"].handler("", { isIdle: () => false });
console.log(JSON.stringify({ names, sent }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_generated_extension_registers_names_and_expands_arguments(bridge, tmp_path: Path) -> None:
    """The extension registers ``dp:go`` and expands arguments the way Pi templates do."""
    install, add = bridge
    install(
        "dp@market",
        {"commands/go.md": "A=$1 B=$2 ALL=$ARGUMENTS REST=${@:2} D=${3:-dflt} E=${9:-none}\n"},
    )
    managed = tmp_path / "managed"
    extension = Path(add({}, managed)["extensions"][0])
    shutil.copy(extension, tmp_path / "extension.mjs")
    driver = tmp_path / "driver.mjs"
    driver.write_text(_NODE_DRIVER, encoding="utf-8")

    completed = subprocess.run(
        ["node", str(driver)], capture_output=True, text=True, timeout=60, check=True
    )

    output = json.loads(completed.stdout)
    assert output["names"] == ["dp:go"]
    assert output["sent"] == [
        ["A=one B=two words ALL=one two words three REST=two words three D=three E=none\n", None],
        ["A= B= ALL= REST= D=dflt E=none\n", {"deliverAs": "followUp"}],
    ]
