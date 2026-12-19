"""Windows write refusals and junction entries."""

import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from omnigent.inner import os_env, windows_os_text
from omnigent.runner.environment_filesystem import CallerProcessFilesystem
from omnigent.windows_reparse import LinkComponentError
from tests.runner import test_fork_environment_filesystem_confinement as confinement

filesystem = confinement.filesystem
layout = confinement.layout

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows confined opens")


@pytest.mark.parametrize("refused_open", ["read", "write"])
def test_refused_write_returns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused_open: str
) -> None:
    target = tmp_path / "data.txt"
    target.write_bytes(b"old")
    refusal = LinkComponentError(target.name)
    opens = [refusal] if refused_open == "read" else [os.open(target, os.O_RDONLY), refusal]
    monkeypatch.setattr(windows_os_text, "open_resolved", Mock(side_effect=opens))
    assert os_env._write_impl(target, "new") == {"error": str(refusal)}
    assert target.read_bytes() == b"old"


@pytest.mark.asyncio
async def test_listing_distinguishes_junctions_from_files(
    filesystem: CallerProcessFilesystem, layout: Path
) -> None:
    (layout / "workspace" / "data.txt").write_bytes(b"data")
    entries = {e.name: (e.type, e.bytes) for e in (await filesystem.list_dir("")).data}
    assert entries["data.txt"] == ("file", 4)
    assert entries["in"] == entries["out"] == ("directory", None)
