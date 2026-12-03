"""Fork-owned tests for codex_model_catalog, kept out of the upstream test file."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnigent.inner import codex_executor
from omnigent.inner.codex_executor import write_required_brokered_model_catalog
from tests.inner.test_codex_model_catalog import _catalog


@pytest.mark.posix_only
def test_required_brokered_catalog_files_are_private(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Completed:
        returncode = 0
        stdout = json.dumps(_catalog()).encode()
        stderr = b""

    monkeypatch.setattr(codex_executor.subprocess, "run", lambda *a, **k: _Completed())

    catalog_path = write_required_brokered_model_catalog(tmp_path, codex_path="/bin/codex")

    assert tmp_path.stat().st_mode & 0o777 == 0o700
    assert catalog_path.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "config.toml").stat().st_mode & 0o777 == 0o600
