"""Pi host skill discovery on Windows: follow the npm ``pi.CMD`` shim to the package ``dist/``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork.windows_pi_skill_sources import _resolve_pi_dist_dir as make_patch
from omnigent.inner import windows_pi
from omnigent.spec import pi_skill_sources

_PACKAGE = "@earendil-works/pi-coding-agent"


def _write_npm_shim_install(prefix: Path) -> tuple[Path, Path]:
    """Lay out an npm global Pi install and return ``(pi.cmd, dist_dir)``."""
    package = prefix / "node_modules" / _PACKAGE
    dist = package / "dist"
    (dist / "bundle").mkdir(parents=True)
    (dist / "bundle" / "cli.js").write_text("// cli\n", encoding="utf-8")
    (dist / "core").mkdir()
    for name in ("settings-manager.js", "package-manager.js", "skills.js"):
        (dist / "core" / name).write_text("// module\n", encoding="utf-8")
    (package / "package.json").write_text(
        json.dumps({"name": _PACKAGE, "bin": {"pi": "dist/bundle/cli.js"}}), encoding="utf-8"
    )
    windows_package = _PACKAGE.replace("/", "\\")
    shim = prefix / "pi.cmd"
    shim.write_text(
        "@ECHO off\r\n"
        '"%_prog%"  "%dp0%\\node_modules\\'
        f'{windows_package}\\dist\\bundle\\cli.js" %*\r\n',
        encoding="utf-8",
    )
    (prefix / "node.exe").write_bytes(b"")
    return shim, dist


def test_shim_resolves_to_the_package_dist_directory(tmp_path: Path) -> None:
    """A ``pi.cmd`` shim has no ``dist`` parent, so the resolver follows it to the package."""
    shim, dist = _write_npm_shim_install(tmp_path / "npm")

    resolver = windows_pi.wrap_pi_dist_dir_resolver(pi_skill_sources._resolve_pi_dist_dir)

    assert resolver(str(shim)) == dist.resolve()


def test_shim_without_node_is_left_unresolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no Node next to the shim or on PATH, the shim cannot run, so no dist is reported."""
    shim, _dist = _write_npm_shim_install(tmp_path / "npm")
    (shim.parent / "node.exe").unlink()
    monkeypatch.setattr(windows_pi.shutil, "which", lambda *_args, **_kwargs: None)

    resolver = windows_pi.wrap_pi_dist_dir_resolver(pi_skill_sources._resolve_pi_dist_dir)

    assert resolver(str(shim)) is None


def test_non_shim_executable_reaches_the_original_unchanged() -> None:
    """A direct ``pi`` executable (POSIX or flat dist layout) keeps the original lookup."""
    seen: list[str] = []

    def original(executable: str) -> str:
        seen.append(executable)
        return "dist"

    resolver = windows_pi.wrap_pi_dist_dir_resolver(original)

    assert resolver("/usr/local/bin/pi") == "dist"
    assert seen == ["/usr/local/bin/pi"]


def test_patch_passes_through_off_windows_and_follows_the_shim_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The patch wraps on every platform; only Windows follows the shim."""
    shim, dist = _write_npm_shim_install(tmp_path / "npm")
    seen: list[str] = []

    def original(executable: str) -> Any:
        seen.append(executable)
        return pi_skill_sources._resolve_pi_dist_dir(executable)

    wrapped: Any = make_patch(original, None)
    assert wrapped is not original

    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", False)
    wrapped(str(shim))
    assert seen == [str(shim)]

    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    assert wrapped(str(shim)) == dist.resolve()


def test_discovery_child_runs_with_the_pinned_home_as_its_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Node reads USERPROFILE for the home on Windows, so the child gets the pinned home there."""
    seen: dict[str, Any] = {}

    def run(*_args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs["env"])
        raise OSError("stop after capturing the environment")

    monkeypatch.setattr(pi_skill_sources.subprocess, "run", run)
    home = tmp_path / "home"
    pi_skill_sources._run_discovery_helper(
        node="node",
        dist_dir=tmp_path / "dist",
        cwd=tmp_path,
        agent_dir=tmp_path / "agent",
        home=home,
        warnings=[],
    )
    assert seen["HOME"] == seen["USERPROFILE"] == str(home)
