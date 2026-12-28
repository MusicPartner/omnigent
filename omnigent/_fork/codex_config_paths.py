"""A private Codex home finds the files that the person's configuration names.

Codex reads a relative path of its configuration against the folder of the file it stands in. Each
session gets a copy of the person's ``config.toml`` in its own home, without the files beside it,
and one missing file makes Codex refuse the whole configuration.
"""

from __future__ import annotations

import copy
import functools
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register


def _point_to_the_person(target: Path, source: Path) -> None:
    """Make the paths in the copy *target* lead where they lead in the person's *source*."""
    import tomlkit

    from omnigent.harnesses.codex_native.launch_args import (
        _resolve_profile_paths,
        _write_private_config,
    )
    from omnigent.inner.codex_config_files import missing_files, read_config

    if not (before := read_config(target)):
        return
    # Not as a tomlkit document: that loses settings beside dotted keys and split tables.
    config = copy.deepcopy(before)
    # The copy is made once: take over what the person has corrected since.
    person = read_config(source)
    for name in missing_files(before, source.parent):
        if name in person:
            config[name] = person[name]
        else:
            del config[name]
    here, there = copy.deepcopy(config), copy.deepcopy(config)
    _resolve_profile_paths(here, target.parent)
    _resolve_profile_paths(there, source.parent)
    if here != there:  # else each path is the same from both folders, and stays as it is written
        _resolve_profile_paths(config, source.parent)
    if config != before:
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
