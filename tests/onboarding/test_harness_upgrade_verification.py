"""An update succeeds only when the installed version moves past the old one."""

from __future__ import annotations

import pytest

from omnigent.harness_versions import LatestVersionClient
from omnigent.onboarding import harness_install, harness_update


class _Program:
    """The Codex program on the host and what its installer makes of it."""

    after = "0.160.0"

    def __init__(self) -> None:
        self.version = "0.160.0"

    def install(self, _cmd: list[str], *, timeout: float) -> tuple[int, str]:
        self.version = self.after
        return 0, ""


@pytest.fixture
def program(monkeypatch: pytest.MonkeyPatch) -> _Program:
    program = _Program()
    monkeypatch.setattr(harness_install, "harness_install_command", lambda key: ["npm"])
    monkeypatch.setattr(harness_install.shutil, "which", lambda name: "/bin/npm")
    monkeypatch.setattr(harness_install, "_run_installer", program.install)
    monkeypatch.setattr(harness_install, "resolve_cli_binary", lambda binary: "/bin/codex")
    monkeypatch.setattr(harness_install, "harness_cli_binary", lambda key: "/bin/codex")
    monkeypatch.setattr(
        harness_install, "harness_cli_installed", lambda key: program.version != "0.100.0"
    )
    monkeypatch.setattr(
        harness_install, "_harness_cli_version_string", lambda *_a, **_k: program.version
    )
    return program


@pytest.mark.parametrize(
    ("before", "after", "status", "error"),
    [
        ("0.160.0", "0.160.0", "failed", "the update ran, but 'codex' did not move past 0.160.0"),
        ("0.090.0", "0.100.0", "failed", "installer completed but 'codex' is still 0.100.0"),
        ("0.160.0", "0.170.0", "ok", None),
        # A version that cannot be compared does not fail an update of a working CLI.
        ("unknown", "unknown", "ok", None),
    ],
)
def test_update_is_judged_by_the_version_after_it(
    program: _Program, before: str, after: str, status: str, error: str | None
) -> None:
    program.version, program.after = before, after
    client = LatestVersionClient(fetch_version=lambda _source, _timeout: "0.170.0")

    outcome = harness_update.update_harness_cli(
        "codex", force=False, running_sessions=0, client=client
    )

    assert outcome.status == status
    assert (outcome.version_before, outcome.version_after) == (before, after)
    assert (outcome.error or "").startswith(error or "")
    assert (outcome.error is None) == (error is None)


def test_install_of_a_working_cli_needs_no_newer_version(program: _Program) -> None:
    assert harness_install.try_install_harness_cli("openai").installed is True
