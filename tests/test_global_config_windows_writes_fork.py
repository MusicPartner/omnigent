"""Global config saves survive another process briefly holding the file open on Windows."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnigent import config, windows_file_locks
from omnigent._fork import patches

patches.install()


def test_global_config_save_retries_one_sharing_violation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(windows_file_locks, "IS_WINDOWS", True)
    monkeypatch.setattr(windows_file_locks.time, "sleep", sleeps.append)
    real_replace = config.os.replace
    failures = iter([True])

    def flaky_replace(source: object, destination: object) -> None:
        if next(failures, False):
            raise PermissionError(32, "The process cannot access the file")
        real_replace(source, destination)

    monkeypatch.setattr(config.os, "replace", flaky_replace)
    target = tmp_path / "config.yaml"
    settings = {"github": {"accounts": {"/repo": "octo"}}}
    config.save_global_config(settings, path=target)
    assert yaml.safe_load(target.read_text(encoding="utf-8")) == settings
    assert len(sleeps) == 1
    assert [path.name for path in tmp_path.iterdir()] == ["config.yaml"]
