"""Windows ``.cmd`` exec-launcher emission, kept beside the upstream sandbox suite."""

from __future__ import annotations

import contextlib
import os
import sys

import pytest

from omnigent.inner.sandbox import SandboxPolicy, create_exec_launcher


def _noop_policy() -> SandboxPolicy:
    """A ``backend_type="none"`` / ``active=False`` policy.

    Skips kernel-level activation so tests don't need bwrap.

    :returns: An inactive :class:`SandboxPolicy`.
    """
    return SandboxPolicy(
        backend_type="none",
        active=False,
        read_roots=None,
        write_roots=[],
        write_files=[],
        allow_network=True,
    )


@pytest.mark.windows_only(reason="upstream builds a WindowsPath before the launcher seam runs")
def test_exec_launcher_on_windows_emits_a_runnable_cmd_script(monkeypatch) -> None:
    """On Windows the launcher must be a ``.cmd`` batch file, not a ``.py``.

    ``CreateProcess`` (what every spawner here uses) never consults file
    associations, so a bare ``.py`` fails with WinError 193; ``.cmd`` is
    handed to ``cmd.exe`` natively. The inline source embeds a literal
    ``%(message)s`` (the logging format string), which a batch file would
    otherwise treat as a variable reference — it must come back doubled.

    ``_project_root`` is stubbed out because it instantiates a bare
    ``pathlib.Path`` from ``__file__``, which itself branches on
    ``os.name`` to pick ``WindowsPath`` vs. ``PosixPath`` — faking
    ``os.name`` for the launcher's own check would otherwise make that
    unrelated call raise ``NotImplementedError`` on this platform. For
    the same reason, the produced path is read back with plain ``open``
    rather than ``pathlib.Path`` — this is a real POSIX path on the test
    host, but ``pathlib`` would otherwise treat it as a ``WindowsPath``.
    """
    import omnigent.inner.sandbox as sandbox_module

    monkeypatch.delenv("OMNIGENT_WINDOWS_EXEC_LAUNCHER", raising=False)
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(sandbox_module, "_project_root", lambda: r"C:\fake\project")
    wrapper_path = create_exec_launcher(sys.executable, _noop_policy())
    try:
        with open(wrapper_path, encoding="utf-8", newline="") as fh:
            script = fh.read()
        assert wrapper_path.endswith(".cmd"), wrapper_path
        assert script.startswith("@echo off\r\n"), script
        # The inline source's literal ``format='%(message)s'`` must come
        # back doubled so cmd.exe doesn't expand it as a variable.
        assert "format='%(message)s'" not in script, script
        assert "format='%%(message)s'" in script, script
        assert f'"{sys.executable}" -I -c "' in script, script
        assert script.rstrip("\r\n").endswith("%*"), script
    finally:
        with contextlib.suppress(OSError):
            os.unlink(wrapper_path)
