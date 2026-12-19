from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace

import pytest

from omnigent.onboarding import copilot_auth
from omnigent.onboarding import fork_copilot_install as install


@pytest.mark.parametrize("case", ["cold", "warm", "offline-package", "offline-runtime"])
def test_explicit_sdk_install(monkeypatch, case):
    present = case in {"warm", "offline-runtime"}
    cached = case == "warm"
    downloads = 0
    calls = []
    timeouts = []
    package = ["install-example-extra"]
    runtime = [sys.executable, "-P", "-m", "copilot", "download-runtime"]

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
        assert nested.reason == "the Copilot SDK is already being installed"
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
    monkeypatch.setattr(copilot_auth, "copilot_install_command", lambda: package)
    monkeypatch.setattr(subprocess, "run", run)

    from omnigent.harness_availability import HARNESS_BINARY_MISSING

    monkeypatch.setitem(
        sys.modules,
        "copilot._cli_download",
        SimpleNamespace(get_cached_cli_path=lambda: "example.exe" if cached else None),
    )
    assert install.fork_readiness({"copilot": True}) == {
        "copilot": True if cached else HARNESS_BINARY_MISSING
    }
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
