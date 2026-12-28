"""A private Codex home finds the files that the person's configuration names.

Codex reads a relative path of its configuration against the folder of the file it stands in. Each
session gets a copy of the person's ``config.toml`` in its own home, without the files beside it,
and one missing file makes Codex refuse the whole configuration.
"""

from __future__ import annotations

import functools
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register

# Without the file of one of these, Codex 0.180 loads no configuration at all.
_NEEDED = ("model_catalog_json", "model_instructions_file", "experimental_compact_prompt_file")


def _missing(config: dict[str, Any], folder: Path) -> dict[str, str]:
    """The needed files that *config*, a file in *folder*, names and that do not exist."""
    from omnigent.harnesses.codex_native.launch_args import absolute_codex_path

    named = {
        name: absolute_codex_path(config[name], folder)
        for name in _NEEDED
        if isinstance(config.get(name), str)
    }
    return {name: path for name, path in named.items() if not Path(path).is_file()}


def _read(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}  # Codex says what is wrong with it.


def missing_config_files(home: Path, cwd: Path) -> list[str]:
    """Name each setting of *home* and of the repository around *cwd* whose file is missing."""
    found = [
        f"{name} names a missing file: {path}"
        for name, path in _missing(_read(home / "config.toml"), home).items()
    ]
    folders = [cwd, *cwd.parents]
    root = next((i for i, folder in enumerate(folders) if (folder / ".git").exists()), 0)
    for folder in folders[: root + 1]:
        file = folder / ".codex" / "config.toml"
        for name, path in _missing(_read(file), file.parent).items():
            found.append(f"{name} names a missing file: {path} (in {file})")
    return found


def _point_to_the_person(target: Path, source: Path) -> None:
    """Make the paths in the copy *target* lead where they lead in the person's *source*."""
    import tomlkit

    from omnigent.harnesses.codex_native.launch_args import (
        _resolve_profile_paths,
        _write_private_config,
    )

    if not (before := _read(target)):
        return
    config = tomlkit.parse(target.read_text(encoding="utf-8"))
    # The copy is made once: take over what the person has corrected since.
    person = _read(source)
    for name in _missing(before, source.parent):
        if name in person:
            config[name] = person[name]
        else:
            del config[name]
    _resolve_profile_paths(config, source.parent)
    if config.unwrap() != before:
        _write_private_config(target, tomlkit.dumps(config))


def _keep_the_persons_paths(original: Callable[..., None], _module: Any) -> Callable[..., None]:
    @functools.wraps(original)
    def _populate_codex_home_config(target_dir: Path, source_dir: Path, **options: Any) -> None:
        original(target_dir, source_dir, **options)
        if target_dir.resolve() != source_dir.resolve():
            _point_to_the_person(target_dir / "config.toml", source_dir / "config.toml")

    return _populate_codex_home_config


register(
    Patch(
        "omnigent.inner.codex_executor",
        "_populate_codex_home_config",
        _keep_the_persons_paths,
        "e7a53200113d16a1",
        "find the files that the person's Codex configuration names by a relative path",
        layer=1,
    )
)
