"""The files that a Codex configuration names, and which of them are missing."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

# Without the file of one of these, Codex 0.180 loads no configuration at all.
_NEEDED = ("model_catalog_json", "model_instructions_file", "experimental_compact_prompt_file")


def missing_files(config: dict[str, Any], folder: Path) -> dict[str, str]:
    """The needed files that *config*, a file in *folder*, names and that do not exist."""
    from omnigent.harnesses.codex_native.launch_args import absolute_codex_path

    named = {
        name: absolute_codex_path(config[name], folder)
        for name in _NEEDED
        if isinstance(config.get(name), str)
    }
    return {name: path for name, path in named.items() if not Path(path).is_file()}


def read_config(path: Path) -> dict[str, Any]:
    try:
        # As Codex does, accept the byte order mark that some Windows editors write.
        return tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}  # Codex says what is wrong with it.


def missing_config_files(home: Path, cwd: Path) -> list[str]:
    """Name each setting of *home*, and of a trusted repository around *cwd*, without its file."""
    from omnigent.mcp_disabled_servers import _canonical_git_root, _codex_layer_trusted

    config = read_config(home / "config.toml")
    found = [
        f"{name} names a missing file: {path}"
        for name, path in missing_files(config, home).items()
    ]
    folders = [cwd, *cwd.parents]
    root = next((i for i, folder in enumerate(folders) if (folder / ".git").exists()), 0)
    trust = (config.get("projects"), folders[root], _canonical_git_root(cwd))
    for folder in folders[: root + 1]:
        if not _codex_layer_trusted(trust[0], folder, *trust[1:]):
            continue
        file = folder / ".codex" / "config.toml"
        for name, path in missing_files(read_config(file), file.parent).items():
            found.append(f"{name} names a missing file: {path} (in {file})")
    return found
