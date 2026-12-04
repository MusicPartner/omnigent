from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from omnigent.models import model_catalog_store, windows_catalog_store


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(windows_catalog_store, "IS_WINDOWS", True)
    original = model_catalog_store.catalog_is_stale
    return windows_catalog_store.wrap_catalog_is_stale(
        model_catalog_store, getattr(original, "__wrapped__", original)
    )


def _write(rows: list[dict[str, object]], age_s: float) -> None:
    model_catalog_store.write_catalog("claude-native", "fp", rows)
    path = model_catalog_store.catalog_path("claude-native", "fp")
    written = time.time() - age_s
    os.utime(path, (written, written))


@pytest.mark.parametrize(
    ("rows", "age_s", "stale"),
    [
        ([], 120.0, True),  # a probe that saw no models is re-checked
        ([], 10.0, False),  # but not more than once a minute
        ([{"id": "haiku"}], 120.0, False),  # real rows keep the normal TTL
        ([{"id": "haiku"}], model_catalog_store.CATALOG_STALE_AFTER_S + 5, True),
    ],
    ids=["empty-old", "empty-fresh", "rows-fresh", "rows-past-ttl"],
)
def test_empty_catalogs_are_rechecked_soon(store, rows, age_s, stale) -> None:
    _write(rows, age_s)

    assert store("claude-native", "fp") is stale


def test_no_catalog_is_not_stale(store) -> None:
    assert store("claude-native", "missing") is False
