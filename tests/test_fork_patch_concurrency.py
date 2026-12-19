"""Concurrent imports must not invalidate patch registry iteration."""

import sys
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from threading import Barrier

import pytest

from omnigent._fork import patches


def test_concurrent_imports_apply_each_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workers = 4
    rounds = 16
    names = [f"fork_import_probe_{index}" for index in range(workers * rounds)]
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(patches, "PATCHES", [])
    # Lengthen the stale-mark scan so other imports can finish during it.
    monkeypatch.setattr(patches, "_APPLIED", {("seed", index) for index in range(25_000)})
    finder = patches._PostImportFinder()
    monkeypatch.setattr(sys, "meta_path", [finder, *sys.meta_path])
    for name in names:
        (tmp_path / f"{name}.py").write_text("value = 1\n", encoding="utf-8")
        patches.register(
            patches.Patch(name, "value", lambda original, _: original + 1, None, "probe")
        )
    finder.refresh()
    ready = Barrier(workers, timeout=10)

    def import_probes(offset: int) -> list[int]:
        ready.wait()
        values = []
        for name in names[offset::workers]:
            try:
                values.append(import_module(name).value)
            finally:
                sys.modules.pop(name, None)
        return values

    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            assert list(pool.map(import_probes, range(workers))) == [[2] * rounds] * workers
    finally:
        sys.setswitchinterval(interval)
