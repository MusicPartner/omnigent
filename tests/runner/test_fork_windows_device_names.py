"""DOS device names are not relative workspace paths on Windows."""

from __future__ import annotations

import sys

import pytest

from omnigent import workspace_fs
from omnigent.entities.environment_filesystem import InvalidPath
from omnigent.runner import environment_filesystem

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows DOS devices")


@pytest.mark.parametrize(
    "path",
    [
        "NUL",
        "con.txt",
        "PrN/log",
        r"dir\aUx.tar.gz",
        "dir/Nul .txt/file",
        "CON/../file",
        *(f"COM{number}" for number in range(1, 10)),
        *(rf"dir\LpT{number}.log/file" for number in range(1, 10)),
    ],
)
def test_relative_paths_refuse_dos_devices(path: str) -> None:
    for module in (environment_filesystem, workspace_fs):
        with pytest.raises(InvalidPath, match="DOS device"):
            module._validate_path(path)


@pytest.mark.parametrize("path", ["console", "file.nul", "com0.txt", "LPT10/log", "auxiliary"])
def test_relative_paths_allow_similar_names(path: str) -> None:
    assert environment_filesystem._validate_path(path) == path
