"""A terminal cwd override cannot leave its root through a Windows junction."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnigent.inner.terminal import CwdOverrideRefused, resolve_cwd_override

pytestmark = pytest.mark.skipif(os.name != "nt", reason="NTFS junctions")


def _junction(link: Path, target: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(target), str(link))  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "override",
    ["direct", "direct/sub", "chained", "loop/../../outside", "loop/../direct"],
)
def test_an_override_that_leaves_the_root_through_a_junction_is_refused(
    tmp_path: Path, override: str
) -> None:
    root = tmp_path / "project"
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (root / "second").mkdir(parents=True)
    _junction(root / "direct", outside)
    _junction(root / "chained", root / "direct")
    # loop -> second -> loop: a junction needs an existing target, so the folder is replaced.
    _junction(root / "loop", root / "second")
    (root / "second").rmdir()
    _junction(root / "second", root / "loop")

    with pytest.raises(CwdOverrideRefused, match="outside the allowed root"):
        resolve_cwd_override(str(root), override)
