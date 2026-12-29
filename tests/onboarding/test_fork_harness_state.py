"""Fork tests: every primary harness gets its state and its sentence by one rule on the host.

The programs are files in the only folder that is searched, and nothing is started: what a
program answers to ``--version`` is given by the test.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnigent import _platform
from omnigent._fork import copilot_native_policy, patches
from omnigent.errors import OmnigentError
from omnigent.host import connect
from omnigent.inner.datamodel import TerminalEnvSpec
from omnigent.onboarding import (
    copilot_auth,
    copilot_cli_login,
    fork_copilot_install,
    harness_install,
    harness_readiness,
    harness_report,
)

patches.install()

# Harness -> the install key of its report, and the program that a start runs. The Claude SDK
# and GitHub Copilot without a terminal bring their own.
HARNESSES: dict[str, tuple[str, str | None]] = {
    "claude-native": ("anthropic", "claude"),
    "claude-sdk": ("anthropic", None),
    "codex-native": ("openai", "codex"),
    "codex": ("openai", "codex"),
    "copilot-native": ("acp:copilot-cli", "copilot"),
    "copilot": ("copilot", None),
    "acp:copilot-cli": ("acp:copilot-cli", "copilot"),
}
# Program -> its name for people, its oldest allowed version, one below it, and its update.
PROGRAMS = {
    "claude": ("Claude Code", "2.1.332", "2.1.331", "claude update"),
    "codex": ("Codex", "0.137.0", "0.136.9", "npm install -g @openai/codex"),
    "copilot": ("GitHub Copilot", "1.0.119", "1.0.118", "copilot update"),
}
WITH_PROGRAM = [harness for harness, (_key, program) in HARNESSES.items() if program]
_SUFFIX = ".exe" if os.name == "nt" else ""


class Host:
    """A host with an empty program folder and an empty config."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        #: Program name -> what it prints for its version; ``None`` never answers.
        self.answers: dict[str, str | None] = {}

    def install(self, name: str, output: str | None, folder: Path | None = None) -> Path:
        program = (folder or self.folder) / f"{name}{_SUFFIX}"
        program.parent.mkdir(exist_ok=True)
        program.write_bytes(b"")
        program.chmod(0o755)
        self.answers[str(program)] = output
        harness_install.invalidate_harness_probe_caches()
        return program

    def run(self, argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        """Stand for the start of a program; only a question for its version is allowed."""
        known = {os.path.normcase(name): output for name, output in self.answers.items()}
        program = os.path.normcase(argv[0])
        assert argv[1:] == ["--version"] and program in known, argv
        output = known[program]
        if output is None:
            raise subprocess.TimeoutExpired(argv, options["timeout"])
        return subprocess.CompletedProcess(argv, 0, output, "")


def _answer(program: str, version: str) -> str:
    return {
        "claude": f"{version} (Claude Code)\n",
        "codex": f"codex-cli {version}\n",
        "copilot": f"GitHub Copilot CLI {version}.\nRun 'copilot update' to check for updates.\n",
    }[program]


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    made = Host(tmp_path / "bin")
    made.folder.mkdir()
    monkeypatch.setenv("PATH", str(made.folder))
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path / "config"))
    for program in PROGRAMS:
        monkeypatch.delenv(f"OMNIGENT_{program.upper()}_PATH", raising=False)
    monkeypatch.setattr(_platform, "_cli_fallback_dirs", tuple)
    monkeypatch.setattr(harness_install, "run_isolated", made.run)
    monkeypatch.setattr("omnigent.inner._proc.run_isolated", made.run)
    monkeypatch.setattr(
        harness_readiness, "native_harness_terminal_supported", lambda _harness: True
    )
    monkeypatch.setattr(harness_readiness, "tmux_unavailable_reason", lambda: None)
    monkeypatch.setattr(fork_copilot_install, "offers_copilot_cli", lambda: True)
    monkeypatch.setattr(fork_copilot_install, "copilot_sdk_is_installed", lambda: False)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: False)
    _sign_in(monkeypatch, True)
    harness_install.invalidate_harness_probe_caches()
    return made


def _sign_in(monkeypatch: pytest.MonkeyPatch, signed_in: bool) -> None:
    """Let every place that can hold a sign-in for Claude and Codex say *signed_in*."""
    for name in (
        "_family_provider_configured",
        "_family_fallback_provider_configured",
        "_ambient_family_env_key_configured",
    ):
        monkeypatch.setattr(harness_readiness, name, lambda _family: signed_in)
    for name in (
        "_global_auth_configured",
        "_claude_token_env_configured",
        "_claude_managed_gateway_configured",
        "_claude_code_login_configured",
        "_databricks_workspace_configured",
    ):
        monkeypatch.setattr(harness_readiness, name, lambda: signed_in)
    monkeypatch.setattr(harness_install, "harness_cli_logged_in", lambda *_a, **_kw: signed_in)
    codex = "omnigent.harnesses.codex_native.main"
    monkeypatch.setattr(
        f"{codex}._codex_auth_json_has_available_credential", lambda _path: signed_in
    )
    monkeypatch.setattr(
        "omnigent.onboarding.codex_auth_readiness.codex_config_effective_auth",
        lambda _path, env: "login",
    )


def _state(harness: str) -> object:
    """What the host lists for *harness*, which New Chat and Settings read."""
    return harness_readiness.configured_harness_map()[harness]


def _sentences(harness: str) -> tuple[str | None, str]:
    """The sentence in the report behind the web, and the one in the host's refusal."""
    key, _program = HARNESSES[harness]
    spec = harness_install.harness_install_spec(key)
    assert spec is not None
    row = harness_report._probe_harness(key, spec)
    return row.cannot_start, harness_install.harness_setup_hint(harness)


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("state", ["ready", "missing", "outdated", "unread", "slow"])
def test_every_harness_says_what_is_wrong_in_the_same_words(
    host: Host, monkeypatch: pytest.MonkeyPatch, harness: str, state: str
) -> None:
    """The list of the host, its report and its refusal agree, for each of the seven."""
    for program, (_name, minimum, below, _update) in PROGRAMS.items():
        if state == "missing":
            continue
        output = {
            "ready": _answer(program, minimum),
            "outdated": _answer(program, below),
            "unread": "hello\n",
            "slow": None,
        }[state]
        host.install(program, output)
    if state != "missing":
        monkeypatch.setattr(fork_copilot_install, "copilot_sdk_is_installed", lambda: True)
        monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: True)
        monkeypatch.setattr(copilot_auth, "copilot_github_token_configured", lambda *_a: True)
    _key, program = HARNESSES[harness]

    found, (reported, refusal) = _state(harness), _sentences(harness)

    if harness == "claude-sdk":
        # It runs its own Claude Code, so the report's row is not about it.
        assert found is True
        assert not any(name in refusal for name in ("too old", "is not installed", "newer"))
        return
    if state == "ready" or (program is None and state != "missing"):
        assert (found, reported) == (True, None)
        return
    if program is None:
        assert found == "binary-missing"
        assert reported is not None and reported.startswith(
            "GitHub Copilot (SDK) is not installed; it brings its own program. Run `omni"
        )
        assert refusal == reported.removesuffix(".")
        return
    name, minimum, below, update = PROGRAMS[program]
    needed = f"{minimum} or newer is needed. Run `{update}`."
    expected = {
        "missing": ("binary-missing", f"{name} is not installed."),
        "outdated": ("version-too-low", f"{name} {below} is too old; {needed}"),
        "unread": ("version-too-low", f"{name} did not report its version; {needed}"),
        "slow": ("cli-unresponsive", f"{name} did not report its version within 10 seconds."),
    }[state]
    assert found == expected[0]
    assert reported is not None
    assert reported == expected[1] or (
        state in ("missing", "slow") and reported.startswith(expected[1])
    )
    # The callers of the refusal end it with a full stop of their own.
    assert refusal == reported.removesuffix(".")


@pytest.mark.parametrize("harness", HARNESSES)
def test_a_missing_sign_in_is_not_said_to_be_a_missing_program(
    host: Host, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    for program, (_name, minimum, _below, _update) in PROGRAMS.items():
        host.install(program, _answer(program, minimum))
    monkeypatch.setattr(fork_copilot_install, "copilot_sdk_is_installed", lambda: True)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: True)
    for name in ("copilot_github_token_configured", "gh_cli_github_token"):
        monkeypatch.setattr(copilot_auth, name, lambda *_a, **_kw: None)
    monkeypatch.setattr(copilot_cli_login, "copilot_cli_login_present", lambda *_a: False)
    _sign_in(monkeypatch, False)

    found, (reported, _refusal) = _state(harness), _sentences(harness)

    # The account of GitHub Copilot is reported beside the list, not in it.
    expected = {"copilot-native": True, "acp:copilot-cli": True, "copilot": False}
    assert found == expected.get(harness, "needs-auth")
    assert reported is None


@pytest.mark.parametrize("harness", WITH_PROGRAM)
def test_the_program_a_variable_names_is_the_one_that_counts(
    host: Host, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    program = str(HARNESSES[harness][1])
    name, minimum, below, _update = PROGRAMS[program]
    variable = f"OMNIGENT_{program.upper()}_PATH"
    host.install(program, _answer(program, minimum))
    old = host.install(program, _answer(program, below), tmp_path / "old")
    monkeypatch.setenv(variable, str(old))

    assert _state(harness) == "version-too-low"
    reported, _refusal = _sentences(harness)
    assert reported == (
        f"{name} {below} is too old; {minimum} or newer is needed. Update {old}, which "
        f"{variable} names, or remove the variable and restart Omnigent."
    )

    gone = tmp_path / "gone" / f"{program}{_SUFFIX}"
    monkeypatch.setenv(variable, str(gone))
    harness_install.invalidate_harness_probe_caches()

    assert _state(harness) == "binary-missing"
    reported, _refusal = _sentences(harness)
    assert reported == (
        f"{name} was not found: {variable} names {gone}. Correct or remove the variable and "
        "restart Omnigent."
    )


@pytest.mark.parametrize(
    ("output", "too_old"),
    [
        (_answer("copilot", "1.0.118"), "1.0.118 is too old"),
        (_answer("copilot", "1.0.119"), None),
        (_answer("copilot", "1.0.119-4"), None),
        (_answer("copilot", "1.0.129-5"), None),
        (_answer("copilot", "1.0.129-beta.1"), None),
        ("", "did not report its version"),
    ],
    ids=["one-below", "minimum", "preview-of-the-minimum", "preview", "named-preview", "silent"],
)
def test_the_start_of_a_copilot_terminal_gives_the_verdict_of_the_list(
    host: Host, output: str, too_old: str | None
) -> None:
    program = host.install("copilot", output)

    refusal = None
    try:
        copilot_native_policy._require_http_hooks(TerminalEnvSpec(command=str(program)))
    except OmnigentError as exc:
        refusal = str(exc)

    if too_old is None:
        assert (_state("copilot-native"), refusal) == (True, None)
        return
    assert _state("copilot-native") == "version-too-low"
    reported, _hint = _sentences("copilot-native")
    assert refusal is not None and reported is not None
    assert too_old in reported and reported.removesuffix(".") in refusal


def test_a_start_reads_the_version_again_behind_an_unchanged_program(host: Host) -> None:
    """The list may keep an answer for a while; the check that guards the policies may not."""
    program = host.install("copilot", _answer("copilot", "1.0.129"))
    assert _state("copilot-native") is True
    host.answers[str(program)] = _answer("copilot", "1.0.81")

    with pytest.raises(OmnigentError, match=r"1\.0\.81 is too old"):
        copilot_native_policy._require_http_hooks(TerminalEnvSpec(command=str(program)))


@pytest.mark.parametrize("harness", ["claude-native", "codex-native", "copilot-native"])
def test_a_sub_agent_s_refusal_quotes_the_sentence(host: Host, harness: str) -> None:
    program = str(HARNESSES[harness][1])
    name, minimum, below, _update = PROGRAMS[program]
    host.install(program, _answer(program, below))

    spec = harness_install.missing_harness_cli(harness)

    # ``sys_session_send`` quotes the hint only when there is no npm package.
    assert spec is not None and spec.package is None
    assert f"{name} {below} is too old; {minimum} or newer is needed" in spec.install_hint


@pytest.mark.parametrize("after", ["1.0.118", "1.0.130"], ids=["still-old", "updated"])
def test_the_update_button_runs_the_program_s_own_update_and_checks_it(
    host: Host, monkeypatch: pytest.MonkeyPatch, after: str
) -> None:
    program = host.install("copilot", _answer("copilot", "1.0.118"))
    updates: list[list[str]] = []

    def installer(argv: list[str], **_options: object) -> tuple[int, str]:
        updates.append(argv)
        host.answers[str(program)] = _answer("copilot", after)
        return 0, ""

    monkeypatch.setattr(harness_install, "_run_installer", installer)

    result = harness_install.try_install_harness_cli("acp:copilot-cli", update=True)

    assert [(Path(argv[0]).stem.lower(), argv[1:]) for argv in updates] == [
        ("copilot", ["update"])
    ]
    assert result.installed is (after == "1.0.130")
    if not result.installed:
        assert "GitHub Copilot 1.0.118 is too old" in (result.reason or "")


def test_the_host_names_the_harnesses_windows_cannot_run(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.native import windows_harness_gate as gate

    def named() -> set[str]:
        prefix = "unavailable:"
        listed = harness_readiness.configured_harness_map()
        return {name.removeprefix(prefix) for name in listed if name.startswith(prefix)}

    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    assert {"pi", "opencode-native", "qwen"} <= named()
    assert not named() & set(HARNESSES)
    # These entries never make the host probe everything again.
    connect._invalidate_quick_probe_cache()
    listed = harness_readiness.configured_harness_map()
    extra = {name: state for name, state in listed.items() if name.startswith("unavailable:")}
    assert connect._unavailable_harness_became_ready(extra) is False
    monkeypatch.setattr(gate, "IS_WINDOWS", False)
    assert named() == set()


def test_the_periodic_check_agrees_with_the_list(host: Host) -> None:
    connect._invalidate_quick_probe_cache()
    names = [*fork_copilot_install.COPILOT_NATIVE_HARNESSES, "acp:copilot-cli"]
    published = {name: _state(name) for name in names}
    assert set(published.values()) == {"binary-missing"}
    assert connect._unavailable_harness_became_ready(published) is False

    host.install("copilot", _answer("copilot", "1.0.129"))
    connect._invalidate_quick_probe_cache()
    assert connect._unavailable_harness_became_ready(published) is True


def test_without_a_multiplexer_that_is_named_first(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.native import windows_harness_gate as gate
    from omnigent.terminals import psmux

    host.install("copilot", _answer("copilot", "1.0.118"))
    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    monkeypatch.setattr(psmux, "native_terminal_supported", lambda: False)
    monkeypatch.setattr(
        harness_readiness, "native_harness_terminal_supported", lambda _harness: False
    )

    hint = harness_install.harness_setup_hint("copilot-native")

    assert "psmux was not found" in hint and "1.0.119" not in hint


@pytest.mark.parametrize("is_windows", [True, False], ids=["windows", "elsewhere"])
def test_native_copilot_shares_the_install_step_of_the_cli(
    host: Host, monkeypatch: pytest.MonkeyPatch, is_windows: bool
) -> None:
    from omnigent.harness_plugins import harness_setup_steps_by_spelling

    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    for harness in fork_copilot_install.COPILOT_NATIVE_HARNESSES:
        assert harness in harness_install.ui_installable_harnesses()
        assert harness_install.ui_install_key(harness) == "acp:copilot-cli"
        assert harness_install.ui_setup_steps(harness) == harness_install.ui_setup_steps(
            "acp:copilot-cli"
        )
        # The update route resolves its key here; a sub-agent's launch check, below.
        assert harness_report.harness_install_key_for(harness) == "acp:copilot-cli"
        assert harness_install.missing_harness_cli(harness) is not None
    assert harness_setup_steps_by_spelling()["copilot-native"][0]["action"] == "install"


def test_the_update_of_the_web_reaches_an_outdated_copilot(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The button of the terminal's card gives the sentence when the update did not help."""
    from omnigent.host.frames import HostInstallHarnessFrame

    host.install("copilot", _answer("copilot", "1.0.118"))
    monkeypatch.setattr(harness_install, "_run_installer", lambda *_a, **_kw: (0, ""))
    process = SimpleNamespace(_fresh_harness_state=lambda: ({}, {}))
    monkeypatch.setattr(connect, "gateway_inference_map", dict)

    answer = connect.HostProcess._handle_install_harness(
        process, HostInstallHarnessFrame(request_id="r", harness="copilot-native")
    )

    assert answer.status == "failed"
    assert "GitHub Copilot 1.0.118 is too old" in (answer.error or "")
