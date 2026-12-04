"""Fork-owned tests: Claude lifecycle evidence reads where ``O_NOFOLLOW`` is missing."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnigent.harnesses.claude_native.windows_lifecycle import read_lifecycle_record


def test_reads_a_record_and_reports_a_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "lifecycle.json"
    assert read_lifecycle_record(path, 64) is None
    path.write_text('{"schema_version": 1}', encoding="utf-8")
    assert read_lifecycle_record(path, 64) == {"schema_version": 1}


@pytest.mark.parametrize("kind", ["hardlink", "directory", "oversize", "list"])
def test_refuses_linked_nonregular_oversize_and_non_record_input(
    tmp_path: Path, kind: str
) -> None:
    path = tmp_path / "lifecycle.json"
    if kind == "hardlink":
        (tmp_path / "other.json").write_text("{}", encoding="utf-8")
        path.hardlink_to(tmp_path / "other.json")
    elif kind == "directory":
        path.mkdir()
    else:
        path.write_text("[]" if kind == "list" else "{}" + " " * 64, encoding="utf-8")

    with pytest.raises(ValueError):
        read_lifecycle_record(path, 64)
