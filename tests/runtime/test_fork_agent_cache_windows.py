"""Concurrent cold loads of one agent must not read a racing realpath as a link redirect."""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent import windows_file_locks, windows_resolve
from omnigent.runtime.agent_cache import AgentCache
from omnigent.stores.artifact_store.local import LocalArtifactStore
from tests._helpers.session import bundle_files

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows realpath")

_AGENT = "0123456789abcdef0123456789abcdef"
_CONFIG = b"spec_version: 1\nname: example\nexecutor:\n  config:\n    harness: claude-sdk\n"
_SKILL = b"---\nname: triage\ndescription: Sorts cards.\n---\nSort the cards.\n"
_FILES = {"config.yaml": _CONFIG, "skills/triage/SKILL.md": _SKILL}


def _cache(tmp_path: Path) -> AgentCache:
    store = LocalArtifactStore(str(tmp_path / "artifacts"))
    store.put(f"{_AGENT}/one", bundle_files(_FILES))
    return AgentCache(artifact_store=store, cache_dir=tmp_path / "cache")


def _hold_a_staged_file(cache: AgentCache, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Open a file of the next bundle the cache extracts, as a virus scanner does."""
    load_spec = cache._load_spec
    held: list[Any] = []

    def load_spec_then_scan(source: Any, *, expand_env: bool, dest: Path | None = None) -> Any:
        spec = load_spec(source, expand_env=expand_env, dest=dest)
        if dest is not None and not held:
            held.append((dest / "config.yaml").open("rb"))
        return spec

    monkeypatch.setattr(cache, "_load_spec", load_spec_then_scan)
    return held


def _record_waits(monkeypatch: pytest.MonkeyPatch, on_wait: Any = lambda: None) -> list[float]:
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        on_wait()

    monkeypatch.setattr(windows_file_locks, "time", SimpleNamespace(sleep=sleep))
    return waits


def test_an_extended_prefix_from_a_racing_realpath_is_not_a_redirect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = _cache(tmp_path)
    expected = cache._cache_path(_AGENT)
    plain_resolve = Path.resolve

    def racing_resolve(self: Path, strict: bool = False) -> Path:
        resolved = plain_resolve(self, strict=strict)
        return Path("\\\\?\\" + str(resolved)) if self.name == _AGENT else resolved

    monkeypatch.setattr(Path, "resolve", racing_resolve)
    assert cache._cache_path(_AGENT) == expected
    assert windows_resolve.resolve_plain(Path("\\\\?\\UNC\\server\\share\\x")) == Path(
        "\\\\server\\share\\x"
    )


def test_a_racing_prefix_on_the_cache_root_is_not_memoized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.runtime import agent_cache

    # The fix is a registry patch; the upstream module imports no fork leaf.
    assert not hasattr(agent_cache, "resolve_plain")
    cache = _cache(tmp_path)
    plain_resolve = Path.resolve

    def racing_resolve(self: Path, strict: bool = False) -> Path:
        resolved = plain_resolve(self, strict=strict)
        return Path("\\\\?\\" + str(resolved)) if self.name == "cache" else resolved

    monkeypatch.setattr(Path, "resolve", racing_resolve)
    root = cache._resolve_cache_root()
    assert not str(root).startswith("\\\\?\\")
    assert cache._resolved_cache_root == root
    assert cache._cache_path(_AGENT) == root / _AGENT


def test_a_junction_at_the_agent_path_is_still_refused(tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "cache").mkdir()
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(tmp_path / "cache" / _AGENT), str(outside)],
        check=True,
        capture_output=True,
    )
    with pytest.raises(ValueError, match="unsafe agent id"):
        cache._cache_path(_AGENT)


def test_swapped_cache_marker_is_ignored(tmp_path: Path) -> None:
    from omnigent.runtime import agent_cache
    from tests._helpers.windows_reparse_points import convert_to_junction

    workdir = _cache(tmp_path)._cache_path(_AGENT)
    workdir.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / agent_cache._LOCATION_MARKER).write_text("outside")
    convert_to_junction(workdir, outside)
    assert agent_cache._published_location(workdir) is None


def test_a_cold_load_waits_for_a_scanner_reading_the_extracted_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses to rename a folder while anything has a file in it open."""
    cache = _cache(tmp_path)
    held = _hold_a_staged_file(cache, monkeypatch)
    waits = _record_waits(monkeypatch, on_wait=lambda: held[0].close())

    loaded = cache.load(_AGENT, f"{_AGENT}/one")

    assert len(waits) == 1
    assert loaded.workdir == tmp_path / "cache" / _AGENT
    assert (loaded.workdir / "config.yaml").read_bytes() == _CONFIG
    assert list((tmp_path / "cache" / ".staging").iterdir()) == []
    # The waiting folder is not part of what is cached.
    [skill] = loaded.spec.skills
    assert type(skill.skill_dir) is type(tmp_path)
    assert cache._specs == {_AGENT: (f"{_AGENT}/one", loaded.spec)}


def test_a_cold_load_gives_up_within_two_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Some callers load on the server's event loop."""
    cache = _cache(tmp_path)
    held = _hold_a_staged_file(cache, monkeypatch)
    waits = _record_waits(monkeypatch)

    try:
        with pytest.raises(PermissionError):
            cache.load(_AGENT, f"{_AGENT}/one")
    finally:
        held[0].close()

    assert 1 < sum(waits) < 2


def test_a_replacement_never_waits_with_the_old_folder_moved_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = _cache(tmp_path)
    before = cache.load(_AGENT, f"{_AGENT}/one")
    held = _hold_a_staged_file(cache, monkeypatch)
    waits = _record_waits(monkeypatch)

    try:
        with pytest.raises(PermissionError):
            cache.replace(_AGENT, f"{_AGENT}/two", bundle_files(_FILES))
    finally:
        held[0].close()

    assert waits == []
    assert cache.load(_AGENT, f"{_AGENT}/one") == before
    assert (before.workdir / "config.yaml").read_bytes() == _CONFIG


def test_concurrent_cold_loads_of_one_agent_all_succeed(tmp_path: Path) -> None:
    errors: list[BaseException] = []
    for attempt in range(40):
        store = LocalArtifactStore(str(tmp_path / "artifacts"))
        store.put(f"{_AGENT}/one", bundle_files({"config.yaml": _CONFIG}))
        cache = AgentCache(artifact_store=store, cache_dir=tmp_path / f"cache{attempt}")
        barrier = threading.Barrier(4)

        def load(cache: AgentCache = cache, barrier: threading.Barrier = barrier) -> None:
            barrier.wait()
            try:
                cache.load(_AGENT, f"{_AGENT}/one")
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=load) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    assert errors == []
