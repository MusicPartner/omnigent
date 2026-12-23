"""Fork-owned Pi settings tests: rooted settings paths on Windows."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from omnigent.inner.pi_settings import prepare_managed_pi_agent_dir


def _rooted(root: Path, posix_path: str) -> str:
    """A rooted settings path as ``root / path`` rebases it (drive-qualified on Windows)."""
    return posix_path if os.name == "posix" else str(root / posix_path)


def test_prepare_managed_pi_agent_dir_copies_settings_and_symlinks_npm(
    tmp_path: Path,
) -> None:
    """Gateway managed dir gets global settings metadata and npm install tree."""
    global_agent = tmp_path / "global-agent"
    global_agent.mkdir()
    (global_agent / "settings.json").write_text(
        json.dumps(
            {
                "extensions": ["/tmp/my-ext.ts"],
                "packages": ["npm:@foo/bar"],
            }
        ),
        encoding="utf-8",
    )
    npm_dir = global_agent / "npm" / "foo"
    npm_dir.mkdir(parents=True)

    managed = tmp_path / "managed"
    managed.mkdir()
    (managed / "models.json").write_text("{}", encoding="utf-8")

    prepare_managed_pi_agent_dir(
        managed,
        overlay={"retry": {"maxRetries": 5}},
        global_agent_dir=global_agent,
    )

    written = json.loads((managed / "settings.json").read_text(encoding="utf-8"))
    assert written["extensions"] == [_rooted(global_agent, "/tmp/my-ext.ts")]
    assert written["packages"] == ["npm:@foo/bar"]
    assert written["retry"] == {"maxRetries": 5}
    probe = managed / "symlink-probe"
    try:
        probe.symlink_to(global_agent / "npm", target_is_directory=True)
    except OSError as exc:
        if os.name == "nt" and exc.winerror == 1314:
            pytest.skip("Windows symlink creation requires Developer Mode or symlink privilege")
        raise
    probe.unlink()
    assert (managed / "npm").is_symlink()
    assert (managed / "npm").resolve() == (global_agent / "npm").resolve()


@pytest.mark.parametrize("parent_relative_root", [False, True])
def test_relative_settings_keep_their_original_root(
    tmp_path: Path, parent_relative_root: bool
) -> None:
    global_agent = tmp_path / "global-agent"
    global_agent.mkdir()
    settings = {
        "extensions": [
            "./custom/demo.js",
            "!custom/disabled.js",
            "-extensions/off.js",
            "-builtin:mcp",
            "-" + str(global_agent / "extensions/disabled.js"),
        ],
        "skills": ["../shared-skills", "/absolute/skills", "~/skills"],
        "packages": [
            "npm:@example/package",
            "./local-package",
            {"source": "../package", "skills": []},
        ],
    }
    settings_path = global_agent / "settings.json"
    settings_path.write_text(json.dumps(settings))
    managed = tmp_path / "managed"
    managed.mkdir()
    (managed / "settings.json").symlink_to(settings_path)

    (tmp_path / "workspace").mkdir()
    root = tmp_path / "workspace/../global-agent" if parent_relative_root else global_agent
    prepare_managed_pi_agent_dir(managed, global_agent_dir=root)

    written = json.loads((managed / "settings.json").read_text())
    assert written["extensions"] == [
        str(global_agent / "custom/demo.js"),
        "!custom/disabled.js",
        "!" + str(global_agent / "custom/disabled.js"),
        "-extensions/off.js",
        "-" + str(global_agent / "extensions/off.js"),
        "-builtin:mcp",
        "-" + str(global_agent / "extensions/disabled.js"),
        "-" + str(managed / "extensions/disabled.js"),
    ]
    assert written["skills"] == [
        str(global_agent / "../shared-skills"),
        _rooted(global_agent, "/absolute/skills"),
        "~/skills",
    ]
    assert written["packages"] == [
        "npm:@example/package",
        str(global_agent / "local-package"),
        {"source": str(global_agent / "../package"), "skills": []},
    ]
    assert json.loads(settings_path.read_text()) == settings
    assert not (managed / "settings.json").is_symlink()
