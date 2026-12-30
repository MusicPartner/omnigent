"""Fork tests: the rows of ``omni setup`` say what the web says of every primary harness."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from rich.text import Text

from omnigent.native import windows_harness_gate
from omnigent.onboarding import (
    copilot_auth,
    copilot_cli_login,
    cursor_auth,
    fork_copilot_install,
    harness_install,
)
from tests.cli.test_configure_models import _capture_setup_overview, _overview_row_names
from tests.onboarding.test_fork_harness_state import (
    PROGRAMS,
    Host,
    _answer,
    _sentences,
    host,  # noqa: F401  (fixture)
)

# Row -> the harness whose state it shows. "Claude" and "Codex" are upstream's rows of the
# credentials, which the harnesses with and without a terminal share.
ROWS = {
    "Claude": "claude-native",
    "Codex": "codex-native",
    "GitHub Copilot": "copilot-native",
    "GitHub Copilot (SDK)": "copilot",
    "Copilot ACP": "acp:copilot-cli",
}
WORDS = {
    "missing": "✗ Not installed",
    "outdated": "✗ Needs upgrade",
    "unread": "✗ Needs upgrade",
    "slow": "✗ Not responding",
}


@pytest.fixture(autouse=True, params=[True, False], ids=["acp-entry", "no-acp-entry"])
def _an_entry_for_copilot_acp(
    request: pytest.FixtureRequest,
    host: Host,  # noqa: F811
    tmp_path: Path,
) -> None:
    if not request.param:
        return
    folder = tmp_path / "config"
    folder.mkdir()
    agents = [{"name": "Copilot ACP", "command": "copilot --acp"}]
    (folder / "config.yaml").write_text(yaml.safe_dump({"acp": {"agents": agents}}))


def _rows(monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[str, str]]:
    """The overview's rows: name -> its status, and the sentence of the open row."""
    options, selectable, descriptions, *_ = _capture_setup_overview(monkeypatch)
    names = _overview_row_names(options, selectable)
    assert len(names) == len(set(names))
    return {
        name: (
            Text.from_markup(option).plain.removeprefix(name).strip(),
            Text.from_markup(description).plain,
        )
        for name, option, description in zip(names, options, descriptions, strict=True)
    }


@pytest.mark.parametrize("state", ["ready", *WORDS])
def test_the_rows_show_the_state_and_the_sentence_of_the_web(
    host: Host,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    state: str,
) -> None:
    if state != "missing":
        monkeypatch.setattr(fork_copilot_install, "copilot_sdk_is_installed", lambda: True)
        monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: True)
        for program, (_name, minimum, below, _update) in PROGRAMS.items():
            output = {
                "ready": _answer(program, minimum),
                "outdated": _answer(program, below),
                "unread": "hello",
            }
            host.install(program, output.get(state))

    rows = _rows(monkeypatch)

    for row, harness in ROWS.items():
        status, description = rows[row]
        # The SDK brings its own program, which is only ever missing.
        if state == "ready" or (harness == "copilot" and state != "missing"):
            assert status not in WORDS.values(), row
            continue
        reported, _refusal = _sentences(harness)
        assert status == WORDS[state], row
        assert reported is not None
        if state == "missing":
            # The person is in `omni setup` already.
            assert "Install with `" in description and "omni setup" not in description, row
        else:
            assert reported in description, row


@pytest.mark.parametrize(
    ("login", "shown"),
    [(True, "✓ GitHub Copilot login"), (False, "✗ Not signed in")],
    ids=["signed-in", "not-signed-in"],
)
def test_the_row_of_the_terminal_shows_its_sign_in(
    host: Host,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    login: bool,
    shown: str,
) -> None:
    host.install("copilot", _answer("copilot", "1.0.129"))
    for name in ("copilot_github_token_configured", "gh_cli_github_token"):
        monkeypatch.setattr(copilot_auth, name, lambda *_a, **_kw: None)
    for variable in copilot_auth.COPILOT_TOKEN_ENV_VARS:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(copilot_cli_login, "copilot_cli_login_present", lambda *_a: login)

    assert _rows(monkeypatch)["GitHub Copilot"][0] == shown


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "elsewhere"])
def test_windows_says_what_it_cannot_run(monkeypatch: pytest.MonkeyPatch, windows: bool) -> None:
    monkeypatch.setattr(windows_harness_gate, "IS_WINDOWS", windows)
    # The rows name an install command only for a program this computer does not have.
    monkeypatch.setattr("omnigent.onboarding.hermes_auth.hermes_cli_installed", lambda: False)
    monkeypatch.setattr(harness_install, "harness_cli_installed", lambda *_a, **_kw: False)

    rows = _rows(monkeypatch)

    for name in ("Pi", "OpenCode", "Qwen Code", "Kiro", "Devin"):
        status, hint = rows[name]
        assert (status == "✗ Not supported on Windows") is windows, name
        assert hint.endswith("is not available on Windows yet. Choose another agent.") is windows
    assert set(ROWS) <= set(rows)
    # Without a terminal these run, so they stay, with a command for the system or none.
    for name, on_windows, elsewhere in (
        ("Claude", "claude.ai/install.ps1 | iex", "claude.ai/install.sh | bash"),
        ("Hermes", "install.ps1 | iex", "install.sh | bash"),
        ("Cursor", "omnigent[cursor]", "cursor.com/install -fsS | bash"),
        ("Antigravity", "omnigent[antigravity]", "omnigent[antigravity]"),
        ("Goose", "no Windows install command. Install `goose` yourself.", "brew install"),
        ("Kimi Code", "no Windows install command. Install `kimi` yourself.", "| bash"),
    ):
        assert (on_windows if windows else elsewhere) in rows[name][1], name
    if windows:
        hints = " ".join(hint for _status, hint in rows.values())
        assert "bash" not in hints and "brew" not in hints


@pytest.mark.parametrize(
    ("installed", "key", "shown"),
    [
        (False, "crsr_key", "✗ Not installed"),
        (True, "", "✗ Not configured"),
        (True, "crsr_key", "✓ SDK ready"),
    ],
)
def test_on_windows_the_row_of_cursor_is_about_its_sdk(
    monkeypatch: pytest.MonkeyPatch, installed: bool, key: str, shown: str
) -> None:
    monkeypatch.setattr(windows_harness_gate, "IS_WINDOWS", True)
    monkeypatch.setattr(cursor_auth, "cursor_sdk_installed", lambda: installed)
    monkeypatch.setenv("CURSOR_API_KEY", key)

    assert _rows(monkeypatch)["Cursor"][0] == shown


@pytest.mark.parametrize(
    ("page", "shown"),
    [
        ("_manage_goose_harness", "Install `goose` yourself."),
        ("_manage_kimi_harness", "Install `kimi` yourself."),
        ("_manage_cursor_native_harness", "The Cursor terminal is not available on Windows"),
        ("_manage_devin_harness", "The Devin terminal is not available on Windows"),
        ("_manage_kiro_harness", "The Kiro terminal is not available on Windows"),
    ],
)
def test_on_windows_a_page_names_no_command_of_another_system(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], page: str, shown: str
) -> None:
    from omnigent import cli_config

    monkeypatch.setattr(windows_harness_gate, "IS_WINDOWS", True)

    getattr(cli_config, page)()

    printed = " ".join(capsys.readouterr().out.split())
    assert shown in printed
    assert "bash" not in printed and "brew" not in printed


def test_on_windows_an_installed_cursor_stays_manageable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(windows_harness_gate, "IS_WINDOWS", True)
    monkeypatch.setattr(harness_install, "harness_cli_installed", lambda key: key == "cursor")
    managed: list[str] = []

    windows_harness_gate.wrap_setup_step(lambda: managed.append("cursor"), "cursor-native")()

    assert managed == ["cursor"]


def test_the_page_of_the_terminal_shows_the_full_sentence(
    host: Host,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    from omnigent import cli_config

    host.install("copilot", _answer("copilot", "1.0.128"))

    for harness, name in (
        ("copilot-native", "GitHub Copilot"),
        ("acp:copilot-cli", "Copilot ACP"),
    ):
        cli_config._show_acp_cli_harness(harness)

        shown = " ".join(capsys.readouterr().out.split())
        assert shown.startswith(f"{name} ✗ Needs upgrade")
        assert "1.0.129 or newer is needed. Run `copilot update`." in shown


@pytest.mark.parametrize(
    ("program", "family", "goes_on"), [("claude", "anthropic", True), ("codex", "openai", False)]
)
def test_setup_offers_no_installer_for_a_program_that_a_variable_names(
    host: Host,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    program: str,
    family: str,
    goes_on: bool,
) -> None:
    from omnigent import cli_config
    from omnigent.onboarding import interactive

    below = PROGRAMS[program][2]
    named = host.install(program, _answer(program, below), folder=tmp_path / "own")
    variable = f"OMNIGENT_{program.upper()}_PATH"
    monkeypatch.setenv(variable, str(named))
    monkeypatch.setattr(interactive, "select", lambda *_a, **_kw: pytest.fail("no offer"))

    # The Claude SDK needs only the credentials that come next.
    assert cli_config._prompt_install_harness(family) is goes_on

    shown = "".join(capsys.readouterr().out.split())
    assert f"which{variable}names" in shown and below in shown
    assert "npminstall" not in shown and "manually" not in shown
