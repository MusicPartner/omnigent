"""Fork tests: native Copilot's readiness and its share in the Copilot CLI's install step."""

from __future__ import annotations

from pathlib import Path

import click
import pytest

from omnigent import _platform
from omnigent._fork import patches
from omnigent.harness_plugins import harness_setup_steps_by_spelling
from omnigent.harnesses.copilot_native import main
from omnigent.host import connect
from omnigent.onboarding import acp_auth, harness_readiness
from omnigent.onboarding import fork_copilot_install as cli
from omnigent.onboarding import harness_install as install
from omnigent.onboarding.fork_copilot_native import (
    COPILOT_NATIVE_HARNESSES,
    copilot_native_availability,
)
from omnigent.onboarding.harness_report import harness_install_key_for

patches.install()


def _resolve_to(monkeypatch: pytest.MonkeyPatch, path: str | None) -> None:
    """The launch's own lookup finds *path*, or no CLI."""

    def resolve() -> str:
        if path is None:
            raise click.ClickException("no CLI")
        return path

    monkeypatch.setattr(main, "resolve_copilot_executable", resolve)


@pytest.mark.parametrize(
    ("terminal", "path", "expected"),
    [
        (True, None, "binary-missing"),
        (True, "/opt/copilot", True),
        # A host without psmux keeps upstream's answer, with or without the CLI.
        (False, None, False),
        (False, "/opt/copilot", False),
    ],
)
def test_the_full_map_the_periodic_check_and_the_launch_check_agree(
    monkeypatch: pytest.MonkeyPatch, terminal: bool, path: str | None, expected: object
) -> None:
    _resolve_to(monkeypatch, path)
    # The person's own ACP entry starts another program, which says nothing about the CLI.
    entry = {"name": "Copilot CLI", "command": "python --acp"}
    monkeypatch.setattr(acp_auth, "load_config", lambda: {"acp": {"agents": [entry]}})
    monkeypatch.setattr(
        harness_readiness, "native_harness_terminal_supported", lambda _harness: terminal
    )
    monkeypatch.setattr(harness_readiness, "tmux_unavailable_reason", lambda: None)
    connect._invalidate_quick_probe_cache()

    full = harness_readiness.configured_harness_map()
    published = {harness: full[harness] for harness in COPILOT_NATIVE_HARNESSES}

    assert published == dict.fromkeys(COPILOT_NATIVE_HARNESSES, expected)
    for harness in COPILOT_NATIVE_HARNESSES:
        assert harness_readiness.harness_is_configured(harness) is (expected is True)
    assert connect._unavailable_harness_became_ready(published) is False


def test_an_installed_cli_ends_the_missing_state_in_the_periodic_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_to(monkeypatch, "/opt/copilot")
    monkeypatch.setattr(
        harness_readiness, "native_harness_terminal_supported", lambda _harness: True
    )
    connect._invalidate_quick_probe_cache()
    assert connect._unavailable_harness_became_ready({"copilot-native": "binary-missing"}) is True


def test_a_cli_named_only_in_the_environment_counts_as_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    program = tmp_path / ("copilot.exe" if _platform.IS_WINDOWS else "copilot")
    program.write_bytes(b"")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setenv("OMNIGENT_COPILOT_PATH", str(program))
    assert copilot_native_availability() is True
    monkeypatch.setenv("OMNIGENT_COPILOT_PATH", str(tmp_path / "gone.exe"))
    assert copilot_native_availability() == "binary-missing"


@pytest.mark.parametrize("is_windows", [True, False], ids=["windows", "elsewhere"])
def test_native_copilot_shares_the_install_step_of_the_cli(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    monkeypatch.setattr(cli, "copilot_cli_path", lambda: None)
    for harness in COPILOT_NATIVE_HARNESSES:
        assert harness in install.ui_installable_harnesses()
        assert install.ui_install_key(harness) == "acp:copilot-cli"
        assert install.ui_setup_steps(harness) == install.ui_setup_steps("acp:copilot-cli")
        # The update route resolves its key here; a sub-agent's launch check, below.
        assert harness_install_key_for(harness) == "acp:copilot-cli"
        assert install.missing_harness_cli(harness) == cli.copilot_cli_install_spec()
    assert harness_setup_steps_by_spelling()["copilot-native"][0]["action"] == "install"
