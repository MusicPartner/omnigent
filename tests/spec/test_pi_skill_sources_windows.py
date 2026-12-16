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


def test_patch_wraps_only_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The registered factory returns the upstream resolver on POSIX and a wrapper on Windows."""

    def original(executable: str) -> None:
        return None

    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", False)
    assert make_patch(original, None) is original

    monkeypatch.setattr("omnigent._platform.IS_WINDOWS", True)
    wrapped: Any = make_patch(original, None)
    assert wrapped is not original
    assert wrapped.__name__ == "_resolve_pi_dist_dir"
