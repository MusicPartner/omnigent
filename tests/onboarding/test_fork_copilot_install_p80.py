from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from omnigent._fork import patches
from omnigent.harness_availability import HARNESS_BINARY_MISSING
from omnigent.onboarding import copilot_auth
from omnigent.onboarding import fork_copilot_install as install
from omnigent.onboarding.fork_harness_state import key_state

patches.install()

# SDK 2's cache contract, for hosts without the SDK: the runtime command and the
# readiness lookup run against these files. ``installed`` checks it against the SDK.
_STAND_IN_CACHE = """
import os, sys
from pathlib import Path

EXE = ".exe" if sys.platform == "win32" else ""

def get_runtime_platform():
    return "stand-in"

def _bundle():
    return Path(os.environ["COPILOT_CLI_EXTRACT_DIR"], "prebuilds", get_runtime_platform())

CLI_VERSION = "1.0.0"

def get_cache_dir(version):
    return Path(os.environ["COPILOT_CLI_EXTRACT_DIR"])

def _runtime_bundle_is_complete(folder, name):
    paths = [folder / part for part in (name, "runtime.node", ".hostless-runtime-assets-v2")]
    return all(path.is_file() and path.stat().st_size for path in paths)

def download_cli():
    _bundle().mkdir(parents=True)
    for part in ("copilot-runtime" + EXE, "runtime.node", ".hostless-runtime-assets-v2"):
        (_bundle() / part).write_bytes(b"example")
"""


def _sdk_state(monkeypatch: pytest.MonkeyPatch) -> object:
    """What a host whose Copilot SDK looked ready lists for it."""
    # The list holds the Copilot CLI agent too, which depends on the programs of this machine.
    monkeypatch.setattr(install, "acp_availability", lambda _harness: HARNESS_BINARY_MISSING)
    return install.fork_readiness({"copilot": True})["copilot"]


def _sdk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sdk: str) -> ModuleType:
    """The SDK's cache module, with an empty cache and no downloads."""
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
        monkeypatch.setitem(sys.modules, "copilot", SimpleNamespace(_cli_download=cache))
        monkeypatch.setitem(sys.modules, "copilot._cli_download", cache)
    monkeypatch.setenv("COPILOT_CLI_EXTRACT_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("COPILOT_SKIP_CLI_DOWNLOAD", "1")
    monkeypatch.setattr(install, "copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(install, "copilot_legacy_sdk_installed", lambda: False)
    return cache


@pytest.mark.parametrize("sdk", ["stand-in", "installed"])
def test_an_updated_sdk_asks_for_its_program_until_a_chat_has_downloaded_it(
    monkeypatch, tmp_path, sdk
):
    """Each SDK version has a program of its own, and only Install adds the ``copilot`` copy."""
    cache = _sdk(monkeypatch, tmp_path, sdk)
    bundle = tmp_path / "cache" / "prebuilds" / cache.get_runtime_platform()
    wrapper = "copilot-runtime.exe" if sys.platform == "win32" else "copilot-runtime"
    asks = (
        "GitHub Copilot (SDK) must download its program once. Press Install under "
        "Settings > Harnesses for that machine."
    )
    bundle.mkdir(parents=True)
    for name in (wrapper, "runtime.node", ".hostless-runtime-assets-v2"):
        assert _sdk_state(monkeypatch) == HARNESS_BINARY_MISSING
        assert key_state("copilot") == (HARNESS_BINARY_MISSING, asks)
        (bundle / name).write_bytes(b"example")

    assert _sdk_state(monkeypatch) is True
    assert key_state("copilot") == (True, None)
    assert install.copilot_sdk_program() == str(bundle / wrapper)


def test_an_sdk_without_its_private_lookup_leaves_the_other_harnesses(monkeypatch, tmp_path):
    cache = _sdk(monkeypatch, tmp_path, "stand-in")
    monkeypatch.delattr(cache, "_runtime_bundle_is_complete")
    monkeypatch.setattr(install, "acp_availability", lambda _harness: HARNESS_BINARY_MISSING)

    states = install.fork_readiness({"copilot": True, "codex": True, "claude-sdk": True})

    assert states["copilot"] == HARNESS_BINARY_MISSING
    assert states["codex"] is True
    assert states["claude-sdk"] is True


@pytest.mark.parametrize(
    "prepare", [install.install_copilot_sdk_for_host, install.cache_copilot_runtime]
)
def test_install_downloads_the_program_of_an_sdk_that_is_there(monkeypatch, tmp_path, prepare):
    _sdk(monkeypatch, tmp_path, "stand-in")
    monkeypatch.setattr(install, "_upgrade_sdk", lambda: True)
    assert _sdk_state(monkeypatch) == HARNESS_BINARY_MISSING
    prepare()
    assert _sdk_state(monkeypatch) is True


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
    monkeypatch.setattr(install, "_upgrade_sdk", lambda: True)
    monkeypatch.setattr(install, "copilot_sdk_installed", lambda: present)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: present)
    monkeypatch.setattr(install, "copilot_install_command", lambda: package)
    monkeypatch.setattr(subprocess, "run", run)

    monkeypatch.setattr(
        install, "copilot_sdk_program", lambda: "example.exe" if present and cached else None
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
