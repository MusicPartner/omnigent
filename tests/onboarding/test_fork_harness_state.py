"""Fork tests: every primary harness gets its state and its sentence by one rule on the host.

The programs are files in the only folder that is searched, and nothing is started: what a
program answers to ``--version`` is given by the test.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import click
import pytest
import yaml

from omnigent import _platform
from omnigent._fork import copilot_native_policy, patches
from omnigent.errors import OmnigentError
from omnigent.host import connect
from omnigent.host.frames import HostLaunchRunnerFrame
from omnigent.host.identity import HostIdentity
from omnigent.inner import copilot_cli_modes
from omnigent.inner.acp_copilot_policy_hook import HookUnavailableError
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.datamodel import TerminalEnvSpec
from omnigent.onboarding import (
    copilot_auth,
    copilot_cli_login,
    copilot_sign_in,
    fork_copilot_install,
    harness_install,
    harness_readiness,
    harness_report,
)

patches.install()

# Harness -> the install key of its report, and the program that a start needs. The Claude SDK
# and GitHub Copilot without a terminal bring their own; the Claude SDK prefers the host's.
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
    "claude": ("Claude Code", "2.1.333", "2.1.332", "claude update"),
    "codex": ("Codex", "0.180.0", "0.179.9", "npm install -g @openai/codex"),
    "copilot": ("GitHub Copilot", "1.0.129", "1.0.128", "copilot update"),
}
WITH_PROGRAM = [harness for harness, (_key, program) in HARNESSES.items() if program]
_SUFFIX = ".exe" if os.name == "nt" else ""


class Host:
    """A host with an empty program folder and an empty config."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        #: Program name -> what it prints for its version; ``None`` never answers.
        self.answers: dict[str, str | None] = {}
        #: What every program ends with.
        self.exit_code = 0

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
        return subprocess.CompletedProcess(argv, self.exit_code, output, "")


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
    monkeypatch.delenv("COPILOT_CLI_PATH", raising=False)
    monkeypatch.setattr(_platform, "_cli_fallback_dirs", tuple)
    monkeypatch.setattr(harness_install, "run_isolated", made.run)
    monkeypatch.setattr("omnigent.inner._proc.run_isolated", made.run)
    monkeypatch.setattr(
        harness_readiness, "native_harness_terminal_supported", lambda _harness: True
    )
    monkeypatch.setattr(harness_readiness, "tmux_unavailable_reason", lambda: None)
    monkeypatch.setattr(fork_copilot_install, "copilot_sdk_is_installed", lambda: False)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: False)
    _sign_in(monkeypatch, True)
    harness_install.invalidate_harness_probe_caches()
    return made


def _sign_in(monkeypatch: pytest.MonkeyPatch, signed_in: bool) -> None:
    """Let every place that can hold a sign-in for the programs say *signed_in*."""
    for module in (copilot_cli_login, copilot_sign_in):
        monkeypatch.setattr(module, "copilot_cli_login_present", lambda *_a: signed_in)
    monkeypatch.delenv("COPILOT_GITHUB_TOKEN", raising=False)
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
        if state in ("ready", "missing"):
            # Without a Claude Code of the host it runs the one that comes with it.
            assert found is True
            assert not any(word in refusal for word in ("too old", "is not installed", "newer"))
            return
        program = "claude"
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
        "slow": (
            "cli-unresponsive",
            f"{name} did not report its version within 10 seconds; {minimum} or newer",
        ),
    }[state]
    assert found == expected[0]
    assert reported is not None
    assert reported == expected[1] or (
        state in ("missing", "slow") and reported.startswith(expected[1])
    )
    # The callers of the refusal end it with a full stop of their own.
    assert refusal == reported.removesuffix(".")


@pytest.mark.parametrize("program", ["claude", "codex"])
def test_the_former_id_of_a_terminal_gets_the_same_sentence(host: Host, program: str) -> None:
    host.install(program, _answer(program, PROGRAMS[program][2]))

    hint = harness_install.harness_setup_hint(f"native-{program}")

    assert "is too old" in hint
    assert hint == harness_install.harness_setup_hint(f"{program}-native")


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
    _sign_in(monkeypatch, False)

    found, (reported, _refusal) = _state(harness), _sentences(harness)

    assert found == "needs-auth"
    assert reported is None
    # A start asks only for the program: a project's connection may stand for the sign-in.
    if HARNESSES[harness][1]:
        assert harness_readiness.harness_is_configured(harness) is True


@pytest.mark.parametrize(
    ("own", "expected"),
    [
        ({"env_passthrough": ["COPILOT_PROVIDER_BASE_URL"]}, True),
        ({"env_passthrough": ["COPILOT_PROVIDERS_CONFIG"]}, True),
        ({"env_passthrough": ["GH_TOKEN"]}, True),
        # Set on the host, but not passed to a runner.
        ({"env_passthrough": ["COPILOT_PROVIDER_BEARER_TOKEN"]}, "needs-auth"),
        # Named, but without a value on this host.
        ({"env_passthrough": ["COPILOT_PROVIDER_API_KEY"]}, "needs-auth"),
        ({"env_passthrough": ["HTTPS_PROXY"]}, "needs-auth"),
        ({"command": "copilot --acp --allow-tool shell"}, "needs-auth"),
        ({"command": "copilot --acp --model gpt-6-luna"}, "needs-auth"),
        ({"model": "gpt-6-luna"}, "needs-auth"),
        ({"workspace_file_mentions": False}, "needs-auth"),
    ],
)
def test_a_copilot_entry_needs_the_sign_in_unless_it_has_its_own_provider_or_token(
    host: Host,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    own: dict[str, object],
    expected: object,
) -> None:
    host.install("copilot", _answer("copilot", PROGRAMS["copilot"][1]))
    _sign_in(monkeypatch, False)
    for name in ("COPILOT_PROVIDER_BASE_URL", "COPILOT_PROVIDERS_CONFIG", "GH_TOKEN"):
        monkeypatch.setenv(name, "set")
    monkeypatch.setenv(
        "OMNIGENT_RUNNER_ENV_PASSTHROUGH",
        "COPILOT_PROVIDER_BASE_URL,COPILOT_PROVIDERS_CONFIG,COPILOT_PROVIDER_API_KEY,GH_TOKEN",
    )
    monkeypatch.setenv("COPILOT_PROVIDER_BEARER_TOKEN", "set")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.com")
    monkeypatch.delenv("COPILOT_PROVIDER_API_KEY", raising=False)
    # An entry with the built-in agent's own name keeps its id.
    agents = [{"name": name, "command": "copilot --acp", **own} for name in ("Copilot CLI", "Own")]
    config = tmp_path / "config" / "config.yaml"
    config.parent.mkdir()
    config.write_text(yaml.safe_dump({"acp": {"agents": agents}}))

    assert _state("acp:copilot-cli") == expected
    assert _state("acp:copilot-cli--own") == expected
    assert _state("copilot-native") == "needs-auth"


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

    if program == "codex":
        # A start of Codex passes over it and runs the one on PATH.
        assert (_state(harness), _sentences(harness)[0]) == (True, None)
        return
    assert _state(harness) == "binary-missing"
    reported, _refusal = _sentences(harness)
    assert reported == (
        f"{name} was not found: {variable} names {gone}. Correct or remove the variable and "
        "restart Omnigent."
    )


def _started(harness: str) -> str | None:
    """The program that a start of *harness* looks up, by the start's own code."""
    from omnigent.harness_startup_config import resolve_harness_command
    from omnigent.harnesses.copilot_native.main import resolve_copilot_executable
    from omnigent.inner import codex_executor, codex_harness
    from omnigent.onboarding.fork_acp_readiness import acp_start

    if harness == "claude-native":
        return _platform.resolve_cli_binary(resolve_harness_command(harness, default="claude"))
    if harness == "codex-native":
        return codex_executor._find_codex_cli()
    if harness == "codex":
        return codex_harness.resolve_harness_path("codex") or codex_executor._find_codex_cli()
    if harness == "acp:copilot-cli":
        return acp_start(harness).program
    try:
        return resolve_copilot_executable()
    except click.ClickException:
        return None


@pytest.mark.parametrize("harness", WITH_PROGRAM)
@pytest.mark.parametrize("named", ["unset", "there", "gone"])
def test_the_list_judges_the_program_that_a_start_runs(
    host: Host, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str, named: str
) -> None:
    key, program = HARNESSES[harness]
    assert program is not None
    answer = _answer(program, PROGRAMS[program][1])
    host.install(program, answer)
    other = tmp_path / "other" / f"{program}{_SUFFIX}"
    if named == "there":
        host.install(program, answer, other.parent)
    if named != "unset":
        monkeypatch.setenv(f"OMNIGENT_{program.upper()}_PATH", str(other))

    started = _started(harness)

    found = harness_install.harness_cli_binary(key)
    assert (found and Path(found)) == (started and Path(started))
    assert (_state(harness) is True) is (started is not None)
    if named == "there":
        assert started and Path(started) == other


@pytest.mark.parametrize("own", ["there", "old", "gone"])
@pytest.mark.parametrize("usual", [True, False])
def test_the_copilot_terminal_is_judged_by_the_program_that_its_config_names(
    host: Host, tmp_path: Path, own: str, usual: bool
) -> None:
    """The list, the host's check before a start and ``omni setup`` agree; ACP is not changed."""
    from omnigent.onboarding.copilot_cli_login import _terminal_row

    if usual:
        host.install("copilot", _answer("copilot", "1.0.129"))
    program = tmp_path / "own" / f"copilot{_SUFFIX}"
    if own != "gone":
        version = "1.0.129" if own == "there" else "1.0.128"
        host.install("copilot", _answer("copilot", version), program.parent)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        f"harness: {{copilot-native: {{command: '{program}'}}}}\n", encoding="utf-8"
    )

    refusal = harness_install.missing_harness_cli("copilot-native")
    row = _terminal_row()

    assert (_state("acp:copilot-cli") is True) is usual
    if own == "there":
        assert (_state("copilot-native"), refusal, row[3]) == (True, None, "ready")
        return
    state, words = {
        "old": ("version-too-low", "1.0.128 is too old"),
        "gone": ("binary-missing", "harness.copilot-native.command"),
    }[own]
    assert _state("copilot-native") == state
    assert refusal is not None and words in (refusal.install_hint or "")
    assert words in harness_install.harness_setup_hint("copilot-native")
    assert row[3] == "missing" and words in row[4]


def _configure(host: Host, tmp_path: Path, harness: str, usual: str, own: str) -> None:
    """Install the program on ``PATH`` and another one that the config names for *harness*."""
    program = str(HARNESSES[harness][1])
    host.install(program, _answer(program, usual))
    named = host.install(program, _answer(program, own), tmp_path / "own")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        f"harness: {{{harness}: {{command: '{named}'}}}}\n", encoding="utf-8"
    )


@pytest.mark.parametrize(("usual", "own"), [("new", "old"), ("old", "new"), ("new", "new")])
@pytest.mark.parametrize("harness", ["claude-native", "codex-native", "codex"])
def test_claude_code_and_codex_are_judged_by_the_programs_that_they_start(
    host: Host, tmp_path: Path, harness: str, usual: str, own: str
) -> None:
    program = str(HARNESSES[harness][1])
    _name, minimum, below, _update = PROGRAMS[program]
    versions = {"new": minimum, "old": below}
    _configure(host, tmp_path, harness, versions[usual], versions[own])

    # The Codex terminal also starts the one on PATH, as its app server.
    starts = own == "new" and (usual == "new" or harness != "codex-native")
    assert harness_readiness.harness_is_configured(harness) is starts
    assert (harness_install.missing_harness_cli(harness) is None) is starts
    assert _state(harness) == (True if starts else "version-too-low")
    if program == "codex" and own == "old":
        assert f"`harness.{harness}.command` in config.yaml" in _sentences(harness)[1]


def test_the_version_row_of_claude_code_shows_the_program_that_the_config_names(
    host: Host, tmp_path: Path
) -> None:
    _name, minimum, below, _update = PROGRAMS["claude"]
    _configure(host, tmp_path, "claude-native", minimum, below)
    spec = harness_install.harness_install_spec("anthropic")
    assert spec is not None

    row = harness_report._probe_harness("anthropic", spec)

    assert (row.installed_version, row.updatable) == (below, False)
    assert f"{below} is too old" in (row.cannot_start or "")


@pytest.mark.parametrize("harness", ["codex-native", "codex"])
def test_the_version_row_of_codex_shows_a_refused_program_that_the_config_names(
    host: Host, tmp_path: Path, harness: str
) -> None:
    _name, minimum, below, _update = PROGRAMS["codex"]
    _configure(host, tmp_path, harness, minimum, below)
    spec = harness_install.harness_install_spec("openai")
    assert spec is not None

    row = harness_report._probe_harness("openai", spec)

    assert (row.installed_version, row.updatable) == (below, False)
    assert f"`harness.{harness}.command` in config.yaml" in (row.cannot_start or "")


@pytest.mark.parametrize(
    ("harness", "name"), [("codex-native", "Codex"), ("copilot-native", "GitHub Copilot")]
)
async def test_a_create_refused_for_an_old_program_says_where_the_versions_are(
    harness: str, name: str
) -> None:
    """Runs upstream's check, whose ``(version-too-low)`` the fork's sentence hangs on."""
    from omnigent.server.routes import _session_harness_readiness as readiness

    host = SimpleNamespace(user_id=None, configured_harnesses={harness: "version-too-low"})

    with pytest.raises(OmnigentError) as refused:
        await readiness.validate_create_harness_readiness(
            harness=harness,
            host_id="host_test",
            parent_session_id=None,
            inherited_runner_id=None,
            user_id=None,
            conversation_store=cast(Any, None),
            host_store=cast(Any, SimpleNamespace(get_host=lambda _id: host)),
        )

    assert refused.value.message == (
        f"{name} is too old on that host. Settings > Harnesses shows the version found and needed."
    )


def test_the_former_variable_of_codex_does_not_count_for_its_terminal(
    host: Host, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.install("codex", _answer("codex", "0.180.0"))
    old = host.install("codex", _answer("codex", "0.179.9"), tmp_path / "old")
    monkeypatch.setenv("HARNESS_CODEX_PATH", str(old))

    assert _started("codex-native") != str(old)
    assert (_state("codex-native"), _sentences("codex-native")[0]) == (True, None)


@pytest.mark.parametrize("update", [False, True], ids=["set-up", "update"])
@pytest.mark.parametrize("program", ["claude", "codex"])
def test_no_installer_runs_for_a_program_that_a_variable_names(
    host: Host, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str, update: bool
) -> None:
    host.install(program, _answer(program, PROGRAMS[program][1]))
    old = host.install(program, _answer(program, PROGRAMS[program][2]), tmp_path / "old")
    monkeypatch.setenv(f"OMNIGENT_{program.upper()}_PATH", str(old))
    monkeypatch.setattr(harness_install, "_run_installer", lambda *_a, **_kw: 1 / 0)
    harness = f"{program}-native"

    result = harness_install.try_install_harness_cli(HARNESSES[harness][0], update=update)

    assert result == harness_install.HarnessInstallResult(False, _sentences(harness)[0])


@pytest.mark.parametrize("own", ["usual", "another", "gone"])
def test_an_acp_entry_with_its_own_path_is_judged_and_updated_by_that_path(
    host: Host, tmp_path: Path, own: str
) -> None:
    below = _answer("copilot", "1.0.128")
    usual = host.install("copilot", below)
    path = tmp_path / own / f"copilot{_SUFFIX}"
    if own == "usual":
        path = usual
    elif own == "another":
        host.install("copilot", below, path.parent)
    agent = {"name": "Mine", "command": f'"{path.as_posix()}" --acp'}
    (tmp_path / "config").mkdir()
    config = yaml.safe_dump({"acp": {"agents": [agent]}})
    (tmp_path / "config" / "config.yaml").write_text(config)

    rows = {row.harness: row for row in harness_report.build_harness_report()}
    row = rows["acp:copilot-cli"]

    assert row.can_update is (own == "usual")
    if own == "gone":
        assert row.cannot_start == (
            f"Mine was not found: its entry in that host's config names {path.as_posix()}. "
            "Correct the command of the entry."
        )
    else:
        assert "1.0.128 is too old" in (row.cannot_start or "")


@pytest.mark.parametrize(
    ("output", "too_old"),
    [
        (_answer("copilot", "1.0.128"), "1.0.128 is too old"),
        (_answer("copilot", "1.0.129"), None),
        (_answer("copilot", "1.0.129-4"), None),
        (_answer("copilot", "1.0.130-beta.1"), None),
        ("Update 1.0.200 available\n" + _answer("copilot", "1.0.81"), "1.0.81 is too old"),
        ("Update for 1.0.81\n" + _answer("copilot", "1.0.129"), None),
        ("", "did not report its version"),
    ],
    ids=[
        "one-below",
        "minimum",
        "preview-of-the-minimum",
        "named-preview",
        "newer-in-a-notice-before-it",
        "older-in-a-notice-before-it",
        "silent",
    ],
)
def test_the_start_of_a_copilot_program_gives_the_verdict_of_the_list(
    host: Host, output: str, too_old: str | None
) -> None:
    program = host.install("copilot", output)

    refusal = None
    try:
        copilot_native_policy._require_http_hooks(TerminalEnvSpec(command=str(program)))
    except OmnigentError as exc:
        refusal = str(exc)
    acp_refusal = None
    try:
        command = f'"{program.as_posix()}" --acp'
        copilot_cli_modes.check_program(AcpExecutor(AcpAgentConfig(command=command)))
    except HookUnavailableError as exc:
        acp_refusal = str(exc)

    if too_old is None:
        assert (_state("copilot-native"), refusal, acp_refusal) == (True, None, None)
        return
    assert _state("copilot-native") == "version-too-low"
    reported, _hint = _sentences("copilot-native")
    assert refusal is not None and reported is not None
    assert too_old in reported and reported.removesuffix(".") in refusal
    assert acp_refusal == reported


@pytest.mark.parametrize("mode", ["manual", "assisted"])
async def test_an_old_copilot_that_an_agent_file_names_is_refused_by_its_start(
    host: Host, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """The host's check sees only the id ``acp`` of such an agent, not its command."""
    monkeypatch.delenv("HARNESS_COPILOT_EXECUTION_MODE", raising=False)
    program = host.install("copilot", _answer("copilot", "1.0.128"))
    assert not harness_readiness.harness_is_configured("acp:copilot-cli")
    assert harness_install.missing_harness_cli("acp") is None
    command = f'"{program.as_posix()}" --acp'
    started = AsyncMock()

    with pytest.raises(HookUnavailableError, match=r"1\.0\.128 is too old; 1\.0\.129 or newer"):
        await copilot_cli_modes.wrap_start(started)(
            AcpExecutor(AcpAgentConfig(command=command, permission_mode=mode))
        )

    started.assert_not_awaited()


@pytest.mark.parametrize("declared", [False, True])
async def test_the_acp_start_asks_copilot_with_the_environment_it_starts_it_with(
    host: Host, monkeypatch: pytest.MonkeyPatch, declared: bool
) -> None:
    """A variable of the host can choose another build; the start hands on only declared ones."""
    program = host.install("copilot", _answer("copilot", "1.0.129"))
    monkeypatch.setenv("COPILOT_CLI_DIST_DIR", "newer-build")
    monkeypatch.setenv("COPILOT_HOME", "home")
    asked: list[dict[str, str]] = []

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        asked.append(options["env"])
        host.answers[str(program)] = _answer(
            "copilot", "1.0.129" if "COPILOT_CLI_DIST_DIR" in options["env"] else "1.0.128"
        )
        return host.run(argv, **options)

    monkeypatch.setattr("omnigent.inner._proc.run_isolated", run)
    passed = ("COPILOT_CLI_DIST_DIR",) if declared else ()
    config = AcpAgentConfig(command=f'"{program.as_posix()}" --acp', env_passthrough=passed)

    if declared:
        copilot_cli_modes.check_program(AcpExecutor(config))
    else:
        with pytest.raises(HookUnavailableError, match=r"1\.0\.128 is too old"):
            copilot_cli_modes.check_program(AcpExecutor(config))

    assert [env["COPILOT_HOME"] for env in asked] == ["home"]


@pytest.mark.parametrize("lists_models", [False, True])
async def test_a_copilot_that_a_package_runner_fetches_is_not_started(
    host: Host, lists_models: bool
) -> None:
    host.install("npx", None)
    executor = AcpExecutor(AcpAgentConfig(command="npx -y @github/copilot@1.0.81 --acp"))
    executor.only_lists_models = lists_models  # type: ignore[attr-defined]
    started = AsyncMock()

    with pytest.raises(HookUnavailableError, match="use `copilot --acp` as the command"):
        await copilot_cli_modes.wrap_start(started)(executor)

    started.assert_not_awaited()


@pytest.mark.parametrize(
    "argument", ["--prefer-version 1.0.81", "--prefer-version=1.0.81", "--no-auto-update"]
)
async def test_an_argument_that_can_start_another_copilot_is_refused_in_both_forms(
    host: Host, argument: str
) -> None:
    program = host.install("copilot", _answer("copilot", "1.0.129"))
    executor = AcpExecutor(AcpAgentConfig(command=f'"{program.as_posix()}" --acp {argument}'))
    started = AsyncMock()

    with pytest.raises(OmnigentError) as terminal:
        copilot_native_policy._require_http_hooks(
            TerminalEnvSpec(command=str(program), args=argument.split())
        )
    with pytest.raises(HookUnavailableError) as acp:
        await copilot_cli_modes.wrap_start(started)(executor)

    started.assert_not_awaited()
    assert f"argument {argument.replace('=', ' ').split()[0]} can start another" in str(acp.value)
    assert str(acp.value) in str(terminal.value)


async def test_a_copilot_that_is_not_there_is_not_called_old(host: Host) -> None:
    missing = (host.folder / "gone" / "copilot").as_posix()
    executor = AcpExecutor(AcpAgentConfig(command=f'"{missing}" --acp'))

    with pytest.raises(HookUnavailableError, match="GitHub Copilot was not found") as refused:
        await copilot_cli_modes.wrap_start(AsyncMock())(executor)

    assert "gone" in str(refused.value) and "newer" not in str(refused.value)


def test_a_program_that_fails_has_no_version_whatever_it_prints(host: Host) -> None:
    program = host.install("copilot", _answer("copilot", "1.0.129"))
    host.exit_code = 1

    with pytest.raises(OmnigentError, match=r"did not report its version; 1\.0\.129 or newer"):
        copilot_native_policy._require_http_hooks(TerminalEnvSpec(command=str(program)))
    assert _state("copilot-native") == "version-too-low"


def test_a_slow_start_does_not_ask_for_an_update(host: Host) -> None:
    program = host.install("copilot", None)

    with pytest.raises(OmnigentError) as refused:
        copilot_native_policy._require_http_hooks(TerminalEnvSpec(command=str(program)))

    assert "did not report its version within 30 seconds" in str(refused.value)
    assert "update" not in str(refused.value).lower()
    assert "update" not in (_sentences("copilot-native")[0] or "").lower()


@pytest.mark.parametrize("known", ["good", "old", "replaced"])
@pytest.mark.parametrize("harness", ["claude-native", "codex-native", "copilot-native"])
def test_a_slow_program_is_judged_by_what_the_same_file_said_before(
    host: Host, harness: str, known: str
) -> None:
    program = str(HARNESSES[harness][1])
    _name, minimum, below, _update = PROGRAMS[program]
    path = host.install(program, _answer(program, below if known == "old" else minimum))
    _state(harness)  # A list of the host reads the version.
    host.answers[str(path)] = None
    if known == "replaced":
        path.write_bytes(b"another program")
    harness_install.invalidate_harness_probe_caches()

    spec = harness_install.missing_harness_cli(harness)
    refusal = None if spec is None else spec.install_hint
    if harness == "copilot-native":
        try:
            copilot_native_policy._require_http_hooks(TerminalEnvSpec(command=str(path)))
            assert refusal is None
        except OmnigentError as exc:
            assert refusal is not None, exc

    words = {"good": None, "old": "is too old", "replaced": "did not report its version"}[known]
    assert refusal is None if words is None else words in (refusal or "")


def test_a_start_reads_the_version_again_behind_an_unchanged_program(host: Host) -> None:
    """The list may keep an answer for a while; the check that guards the policies may not."""
    program = host.install("copilot", _answer("copilot", "1.0.129"))
    assert _state("copilot-native") is True
    host.answers[str(program)] = _answer("copilot", "1.0.81")

    with pytest.raises(OmnigentError, match=r"1\.0\.81 is too old"):
        copilot_native_policy._require_http_hooks(TerminalEnvSpec(command=str(program)))


class _Started(Exception):
    """The launch passed its checks."""


@pytest.mark.parametrize("bound", [True, False], ids=["connection", "no-connection"])
@pytest.mark.parametrize("output", [None, "no number"], ids=["hangs", "no-version"])
@pytest.mark.parametrize("harness", WITH_PROGRAM)
async def test_a_launch_asks_a_program_for_its_version_once(
    host: Host,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    harness: str,
    output: str | None,
    bound: bool,
) -> None:
    """A launch is answered within the server's wait, with the reason when it is refused.

    A program that hangs is refused too: nobody can tell that it is new enough.
    """
    from omnigent.server.routes._sessions.common import _HOST_LAUNCH_RESULT_TIMEOUT_S

    program = host.install(str(HARNESSES[harness][1]), output)
    limits: list[float] = []

    def run(argv: list[str], **options: Any) -> Any:
        limits.append(options["timeout"])
        return host.run(argv, **options)

    def start(_token: str) -> str:
        raise _Started

    async def launch() -> str | None:
        """The host's refusal, or ``None`` when it goes on to start the runner."""
        frame = HostLaunchRunnerFrame(
            request_id="r",
            binding_token="",
            workspace=str(tmp_path),
            harness=harness,
            inference_config=cast(Any, object()) if bound else None,
        )
        try:
            return (await process._handle_launch(frame)).error
        except _Started:
            return None

    monkeypatch.setattr(harness_install, "run_isolated", run)
    monkeypatch.setattr("omnigent.inference_config.binding_for_harness", lambda *_a: object())
    monkeypatch.setattr(connect, "token_bound_runner_id", start)
    process = connect.HostProcess(
        identity=HostIdentity(host_id="host_test", name="test-laptop"),
        server_url="http://localhost:8000",
    )
    refusal = await launch()

    assert len(limits) == 1 and sum(limits) <= _HOST_LAUNCH_RESULT_TIMEOUT_S / 2
    assert refusal is not None and "did not report its version" in refusal
    # Only for that launch: the next one asks again.
    host.answers[str(program)] = _answer(program.stem, "99.0.0")
    assert await launch() is None
    assert len(limits) == 2


@pytest.mark.parametrize(
    "harness", ["claude-native", "claude-sdk", "codex-native", "codex", "copilot-native"]
)
def test_a_sub_agent_s_refusal_quotes_the_sentence(host: Host, harness: str) -> None:
    program = HARNESSES[harness][1] or "claude"
    name, minimum, below, _update = PROGRAMS[program]
    host.install(program, _answer(program, below))

    spec = harness_install.missing_harness_cli(harness)

    # ``sys_session_send`` quotes the hint only when there is no npm package.
    assert spec is not None and spec.package is None
    assert f"{name} {below} is too old; {minimum} or newer is needed" in spec.install_hint


@pytest.mark.parametrize("after", ["1.0.128", "1.0.130"], ids=["still-old", "updated"])
def test_the_update_button_runs_the_program_s_own_update_and_checks_it(
    host: Host, monkeypatch: pytest.MonkeyPatch, after: str
) -> None:
    program = host.install("copilot", _answer("copilot", "1.0.128"))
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
        assert "GitHub Copilot 1.0.128 is too old" in (result.reason or "")


def test_the_host_marks_the_harnesses_windows_cannot_run(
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


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "elsewhere"])
def test_the_sentence_of_a_missing_copilot_names_the_install_of_its_system(
    host: Host, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", windows)
    install = "winget install GitHub.Copilot" if windows else "npm install -g @github/copilot"

    for harness in ("copilot-native", "acp:copilot-cli"):
        assert _sentences(harness)[0] == (
            f"GitHub Copilot is not installed. Run `{install}` on that machine to install it."
        )


@pytest.mark.parametrize(("version", "state"), [("1.0.128", "version-too-low"), ("1.0.129", True)])
def test_a_program_that_replaces_the_copilot_sdk_s_own_is_held_to_the_minimum(
    host: Host, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str, state: object
) -> None:
    monkeypatch.setattr(fork_copilot_install, "copilot_sdk_is_installed", lambda: True)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(copilot_auth, "copilot_github_token_configured", lambda *_a: True)
    assert _state("copilot") is True
    program = host.install("copilot", _answer("copilot", version), tmp_path / "own")
    monkeypatch.setenv("COPILOT_CLI_PATH", str(program))

    assert _state("copilot") == state
    assert harness_readiness.harness_is_configured("copilot") is (state is True)


def test_the_report_shows_the_version_of_the_sdk(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert harness_report.harness_cli_version_probe("copilot") == (False, None)
    monkeypatch.setattr(fork_copilot_install, "copilot_sdk_is_installed", lambda: True)
    monkeypatch.setattr(fork_copilot_install, "copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(fork_copilot_install, "dist_version", lambda _name: "2.1.0")

    spec = harness_install.harness_install_spec("copilot")
    assert spec is not None
    row = harness_report._probe_harness("copilot", spec)

    assert (row.installed_version, row.cannot_start) == ("2.1.0", None)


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

    host.install("copilot", _answer("copilot", "1.0.128"))
    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    monkeypatch.setattr(psmux, "native_terminal_supported", lambda: False)
    monkeypatch.setattr(
        harness_readiness, "native_harness_terminal_supported", lambda _harness: False
    )

    hint = harness_install.harness_setup_hint("copilot-native")

    assert "psmux was not found" in hint and "1.0.129" not in hint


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
