from __future__ import annotations

import importlib.util
import subprocess
import sys
from types import SimpleNamespace

import pytest

from omnigent.harness_availability import HARNESS_BINARY_MISSING
from omnigent.onboarding import copilot_auth
from omnigent.onboarding import fork_copilot_install as install

# SDK 2's cache contract, for hosts without the SDK: the runtime command and the
# readiness lookup run against these files. ``installed`` checks it against the SDK.
_STAND_IN_CACHE = """
import os, shutil, sys
from pathlib import Path

EXE = ".exe" if sys.platform == "win32" else ""

def get_runtime_platform():
    return "stand-in"

def get_cli_binary_name():
    return "copilot" + EXE

def _bundle():
    return Path(os.environ["COPILOT_CLI_EXTRACT_DIR"], "prebuilds", get_runtime_platform())

def get_cached_cli_path():
    names = [get_cli_binary_name(), "copilot-runtime" + EXE, "runtime.node"]
    paths = [_bundle() / name for name in [*names, ".hostless-runtime-assets-v2"]]
    complete = all(path.is_file() and path.stat().st_size for path in paths)
    return str(paths[0]) if complete else None

def download_cli():
    shutil.copyfile(_bundle() / ("copilot-runtime" + EXE), _bundle() / get_cli_binary_name())
"""


def _sdk_state(monkeypatch: pytest.MonkeyPatch) -> object:
    """What a host whose Copilot SDK looked ready lists for it."""
    # The list holds the Copilot CLI agent too, which depends on the programs of this machine.
    monkeypatch.setattr(install, "acp_availability", lambda _harness: HARNESS_BINARY_MISSING)
    return install.fork_readiness({"copilot": True})["copilot"]


@pytest.mark.parametrize("sdk", ["stand-in", "installed"])
@pytest.mark.parametrize(
    "prepare", [install.install_copilot_sdk_for_host, install.cache_copilot_runtime]
)
def test_cached_runtime_without_its_alias_is_missing_until_prepared(
    monkeypatch, tmp_path, prepare, sdk
):
    if sdk == "installed":
        cache = pytest.importorskip("copilot._cli_download")
    else:
        package = tmp_path / "sdk" / "copilot"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "_cli_download.py").write_text(_STAND_IN_CACHE, encoding="utf-8")
        monkeypatch.setenv("PYTHONPATH", str(package.parent))
        spec = importlib.util.spec_from_file_location(
            "copilot._cli_download", package / "_cli_download.py"
        )
        cache = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cache)
        monkeypatch.setitem(sys.modules, "copilot._cli_download", cache)
    monkeypatch.setenv("COPILOT_CLI_EXTRACT_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("COPILOT_SKIP_CLI_DOWNLOAD", "1")
    monkeypatch.setattr(install, "copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(install, "copilot_legacy_sdk_installed", lambda: False)
    bundle = tmp_path / "cache" / "prebuilds" / cache.get_runtime_platform()
    bundle.mkdir(parents=True)
    wrapper = "copilot-runtime.exe" if sys.platform == "win32" else "copilot-runtime"
    for name in (wrapper, "runtime.node", ".hostless-runtime-assets-v2"):
        (bundle / name).write_bytes(b"example")

    assert _sdk_state(monkeypatch) == HARNESS_BINARY_MISSING
    prepare()
    assert _sdk_state(monkeypatch) is True
    assert (bundle / cache.get_cli_binary_name()).read_bytes() == b"example"


@pytest.mark.parametrize("case", ["cold", "warm", "offline-package", "offline-runtime"])
def test_explicit_sdk_install(monkeypatch, case):
    present = case in {"warm", "offline-runtime"}
    cached = case == "warm"
    downloads = 0
    calls = []
    timeouts = []
    package = ["install-example-extra"]
    runtime = install._RUNTIME_COMMAND

    from omnigent.server.routes.hosts import _INSTALL_HARNESS_TIMEOUT_S

    def run(argv, *, check, timeout):
        nonlocal present, cached, downloads
        calls.append(argv)
        timeouts.append(timeout)
        if argv == package:
            present = case != "offline-package"
            return subprocess.CompletedProcess(argv, int(not present))
        assert argv == runtime
        nested = install.install_copilot_sdk_for_host()
        assert not nested.installed
        assert nested.reason == "GitHub Copilot (SDK) is already being installed."
        if not cached:
            downloads += 1
            if case == "offline-runtime":
                assert check
                raise subprocess.CalledProcessError(1, argv)
            cached = True
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(install, "copilot_legacy_sdk_installed", lambda: False)
    monkeypatch.setattr(install, "copilot_sdk_installed", lambda: present)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: present)
    monkeypatch.setattr(install, "copilot_install_command", lambda: package)
    monkeypatch.setattr(subprocess, "run", run)

    monkeypatch.setitem(
        sys.modules,
        "copilot._cli_download",
        SimpleNamespace(get_cached_cli_path=lambda: "example.exe" if cached else None),
    )
    assert _sdk_state(monkeypatch) == (True if cached else HARNESS_BINARY_MISSING)
    from omnigent.host.connect import harness_cli_installed

    assert harness_cli_installed("copilot") is cached
    assert not calls

    result = install.install_copilot_sdk_for_host()
    assert sum(timeouts) < _INSTALL_HARNESS_TIMEOUT_S
    assert result.installed is (case in {"cold", "warm"})
    assert (result.reason is None) is result.installed
    if case == "cold":
        assert install.install_copilot_sdk_for_host().installed
    assert (
        calls
        == {
            "cold": [package, runtime],
            "warm": [],
            "offline-package": [package],
            "offline-runtime": [runtime],
        }[case]
    )
    assert downloads == (0 if case in {"warm", "offline-package"} else 1)
