"""The generated listing of fork patches by target module matches the registry."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

from omnigent._fork import patches

_SCRIPT = Path(__file__).resolve().parents[1] / "dev" / "fork" / "list_patches_by_module.py"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("list_patches_by_module", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_listing_is_written_to_the_given_path(tmp_path: Path) -> None:
    script = _script()
    output = tmp_path / "listing.md"
    assert script.main([str(output)]) == 0
    assert output.read_text(encoding="utf-8") == script.render()


def test_listing_groups_every_patch_under_its_target_module() -> None:
    text = _script().render()
    for patch in patches.PATCHES:
        section = text.split(f"## `{patch.module}`\n", 1)[1].split("\n## ", 1)[0]
        assert f"| `{patch.attr}` |" in section


def test_listing_keeps_apply_order_within_a_module() -> None:
    text = _script().render()
    for module in {patch.module for patch in patches.PATCHES}:
        attrs = [patch.attr for patch in patches.patches_for(module)]
        section = text.split(f"## `{module}`\n", 1)[1].split("\n## ", 1)[0]
        listed = [line.split("`")[1] for line in section.splitlines() if line.startswith("| `")]
        assert listed == attrs


def test_listing_names_the_wrappers_that_replace_their_target() -> None:
    rows = [line for line in _script().render().splitlines() if "| **Replaces**: " in line]
    replacing = [patch for patch in patches.PATCHES if patch.replaces]
    assert replacing
    assert len(rows) == len(replacing)
