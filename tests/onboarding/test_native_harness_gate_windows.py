"""Which harnesses Windows refuses, in a terminal and without one."""

from __future__ import annotations

import shutil
from importlib import import_module
from types import SimpleNamespace
from typing import Any

import click
import pytest
from click.testing import CliRunner

import omnigent.cli_common as cli_common
import omnigent.onboarding.harness_readiness as readiness
from omnigent.native import windows_harness_gate as gate
from omnigent.onboarding import harness_install
from omnigent.policies.windows_host_dialect import CAP_OS_SHELL_POWERSHELL


@pytest.mark.parametrize("base", sorted(gate.WINDOWS_REFUSED_TERMINALS))
@pytest.mark.parametrize("spelling", ["{}-native", "native-{}"])
def test_refused_terminals_are_unavailable_on_windows(base: str, spelling: str) -> None:
    reason = gate.harness_unavailable_reason(spelling.format(base), windows=True)

    assert reason is not None and "is not available on Windows yet" in reason


@pytest.mark.parametrize(
    ("harness", "subject"),
    [
        ("agy-native", "The Antigravity terminal"),
        ("opencode-native", "The OpenCode terminal"),
        ("opencode", "The OpenCode terminal"),
        ("pi-native", "Pi"),
        ("pi", "Pi"),
        ("qwen-native", "Qwen Code"),
        ("qwen", "Qwen Code"),
        ("qwen-code", "Qwen Code"),
    ],
)
def test_the_reason_names_the_harness(harness: str, subject: str) -> None:
    reason = gate.harness_unavailable_reason(harness, windows=True)

    assert reason == f"{subject} is not available on Windows yet. Choose another agent."


@pytest.mark.parametrize("harness", ["goose", "cursor", "hermes", "acp:goose", "claude-sdk"])
def test_a_refused_terminal_does_not_refuse_the_harness_without_one(harness: str) -> None:
    assert gate.harness_unavailable_reason(harness, windows=True) is None


@pytest.mark.parametrize("harness", ["claude-native", "codex-native"])
def test_psmux_alone_makes_a_harness_available(
    harness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every launch resolves psmux itself, so no ``tmux`` alias has to be on PATH."""
    monkeypatch.setattr(readiness, "IS_WINDOWS", True)
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: True)
    monkeypatch.setattr(shutil, "which", lambda name, *_, **__: None if name == "tmux" else name)

    assert readiness.native_harness_terminal_supported(harness) is True


@pytest.mark.parametrize("harness", sorted({*readiness.NATIVE_HARNESSES, "pi", "qwen"}))
def test_posix_availability_is_unchanged(harness: str) -> None:
    assert gate.harness_unavailable_reason(harness, windows=False) is None


def test_readiness_predicate_follows_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "IS_WINDOWS", True)
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: True)

    assert readiness.native_harness_terminal_supported("cursor-native") is False
    assert readiness.native_harness_terminal_supported("claude-native") is True
    assert readiness._harness_availability("cursor-native") is False
    assert readiness._harness_availability_core("goose-native") is False
    assert readiness.harness_is_configured("kiro-native") is False
    for harness in ("pi", "qwen", "qwen-code"):
        assert readiness.harness_is_configured(harness) is False


def test_readiness_posix_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "IS_WINDOWS", False)
    monkeypatch.setattr(readiness, "native_terminal_supported", lambda: True)

    assert readiness.native_harness_terminal_supported("cursor-native") is True


def test_cli_guard_refuses_gated_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_common, "IS_WINDOWS", True)
    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: True)

    with pytest.raises(click.ClickException, match="terminal is not available on Windows yet"):
        cli_common.reject_native_on_windows("cursor")
    for harness in ("claude", "codex"):
        cli_common.reject_native_on_windows(harness)


def test_cli_guard_posix_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_common, "IS_WINDOWS", False)

    cli_common.reject_native_on_windows("cursor")


@pytest.fixture
def refused_launches(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Run as Windows with psmux and record every launch that gets past the refusal."""
    started: list[str] = []
    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    monkeypatch.setattr(cli_common, "IS_WINDOWS", True)
    monkeypatch.setattr("omnigent.terminals.psmux.native_terminal_supported", lambda: True)
    monkeypatch.setattr("omnigent.cli._ensure_backend", lambda _server: "http://localhost:0")
    monkeypatch.setattr("omnigent.cli._load_effective_config", dict)
    for base in gate.WINDOWS_REFUSED_TERMINALS:
        main = import_module(f"omnigent.harnesses.{base}_native.main")
        monkeypatch.setattr(main, "_preflight_local_tools", lambda *_a: None)
        monkeypatch.setattr(
            main, "_run_with_remote_server", lambda *_a, base=base, **_k: started.append(base)
        )
    return started


@pytest.mark.parametrize("base", sorted(gate.WINDOWS_REFUSED_TERMINALS))
@pytest.mark.parametrize("arguments", [["{}"], ["run", "--harness", "{}-native"]], ids=" ".join)
def test_launch_command_says_why_before_a_session(
    refused_launches: list[str], base: str, arguments: list[str]
) -> None:
    _assert_refused([argument.format(base) for argument in arguments], base)
    assert refused_launches == []


@pytest.mark.parametrize("harness", ["pi", "qwen", "opencode"])
def test_run_says_why_for_a_harness_without_a_terminal(
    refused_launches: list[str], harness: str
) -> None:
    _assert_refused(["run", "--harness", harness], harness)
    assert refused_launches == []


def _assert_refused(arguments: list[str], base: str) -> None:
    from omnigent.cli import cli

    result = CliRunner().invoke(cli, arguments)

    assert result.exit_code == 1
    reason = gate.harness_unavailable_reason(f"{base}-native", windows=True)
    assert reason is not None and reason in result.output


@pytest.mark.parametrize(
    ("key", "arguments"),
    [
        *((key, {}) for key in ("devin", "opencode", "pi", "qwen")),
        *((key, {"update": True}) for key in ("devin", "opencode")),
    ],
)
def test_a_refused_harness_is_not_installed(
    monkeypatch: pytest.MonkeyPatch, key: str, arguments: dict[str, bool]
) -> None:
    """OpenCode's installer would run ``bash -c``, which on Windows can open WSL."""
    ran: list[Any] = []
    monkeypatch.setattr(harness_install, "_run_installer", lambda *a, **_k: ran.append(a))
    monkeypatch.setattr(gate, "IS_WINDOWS", True)

    result = harness_install.try_install_harness_cli(key, **arguments)

    assert result == (False, gate.harness_unavailable_reason(key))
    assert ran == []


@pytest.mark.parametrize("key", ["pi", "qwen"])
def test_npm_still_updates_a_program_that_a_persons_own_acp_agent_can_use(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    ran: list[list[str]] = []

    def run_installer(command: list[str], **_options: float) -> tuple[int, str]:
        ran.append(command)
        return 0, ""

    monkeypatch.setattr(harness_install, "_run_installer", run_installer)
    monkeypatch.setattr(harness_install, "harness_cli_installed", lambda *_a, **_k: True)
    monkeypatch.setattr(harness_install, "resolve_cli_binary", lambda name: name)
    monkeypatch.setattr(shutil, "which", lambda name, *_, **__: name)
    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    install: Any = harness_install.try_install_harness_cli

    assert install(key, update=True) == (True, None)
    assert [command[:3] for command in ran] == [["npm", "install", "-g"]]


@pytest.mark.parametrize(
    ("manager", "arguments", "harness"),
    [
        ("_manage_opencode_harness", (), "opencode"),
        ("_manage_qwen_harness", (), "qwen"),
        ("_manage_harness_providers", ("pi",), "pi"),
    ],
)
def test_setup_gives_the_reason_instead_of_an_install(
    monkeypatch: pytest.MonkeyPatch, manager: str, arguments: tuple[str, ...], harness: str
) -> None:
    from omnigent import cli_config
    from omnigent.onboarding import interactive

    asked: list[str] = []
    printed: list[str] = []
    monkeypatch.setattr(interactive, "select", lambda title, *_a, **_k: asked.append(title))
    monkeypatch.setattr(interactive, "console", SimpleNamespace(print=printed.append))
    monkeypatch.setattr(harness_install, "harness_cli_installed", lambda *_a, **_k: False)
    monkeypatch.setattr(gate, "IS_WINDOWS", True)

    getattr(cli_config, manager)(*arguments)

    reason = gate.harness_unavailable_reason(harness)
    assert reason is not None and [line.strip() for line in printed] == [reason]
    assert asked == []


def test_setup_still_signs_in_a_qwen_that_is_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A person's own ACP agent uses that sign-in."""
    from omnigent import cli_config
    from omnigent.onboarding import interactive

    asked: list[str] = []
    monkeypatch.setattr(interactive, "select", lambda title, *_a, **_k: asked.append(title) or -1)
    monkeypatch.setattr(harness_install, "harness_cli_installed", lambda *_a, **_k: True)
    monkeypatch.setattr(gate, "IS_WINDOWS", True)

    cli_config._manage_qwen_harness()

    assert len(asked) == 1 and asked[0].startswith("Qwen Code")


@pytest.mark.parametrize(
    ("harness", "capabilities", "named"),
    [
        ("pi", [CAP_OS_SHELL_POWERSHELL], True),
        ("pi", [], False),
        ("pi", None, False),
        ("jcode", [CAP_OS_SHELL_POWERSHELL], False),
    ],
    ids=["refused-there", "linux-host", "host-not-connected", "not-refused"],
)
async def test_a_create_names_windows_only_where_windows_refuses(
    monkeypatch: pytest.MonkeyPatch, harness: str, capabilities: list[str] | None, named: bool
) -> None:
    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.server import windows_host_shell
    from omnigent.server.routes import _host_launch, _session_harness_readiness

    host = SimpleNamespace(user_id=None, configured_harnesses={harness: False})
    monkeypatch.setattr(_host_launch, "resolve_host_owner", lambda **_k: host)
    connected = {}
    if capabilities is not None:
        connected["host"] = SimpleNamespace(hello=SimpleNamespace(capabilities=capabilities))
    monkeypatch.setattr(windows_host_shell, "_registry", lambda: connected)
    stores: Any = object()

    with pytest.raises(OmnigentError) as refused:
        await _session_harness_readiness.validate_create_harness_readiness(
            harness=harness,
            host_id="host",
            parent_session_id=None,
            inherited_runner_id=None,
            user_id=None,
            conversation_store=stores,
            host_store=stores,
        )

    assert refused.value.code == ErrorCode.HARNESS_NOT_CONFIGURED
    assert ("That host runs Windows" in refused.value.message) is named
    if named:
        reason = gate.harness_unavailable_reason(harness, windows=True)
        assert reason is not None and refused.value.message.endswith(reason)


def test_an_old_pi_is_not_told_to_upgrade_where_no_pi_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.harnesses.pi_native import main

    monkeypatch.setattr(gate, "IS_WINDOWS", True)
    main.check_pi_cli_version_floor((0, 0, 1))
    monkeypatch.setattr(gate, "IS_WINDOWS", False)
    with pytest.raises(main.PiNativeCliOutdatedError):
        main.check_pi_cli_version_floor((0, 0, 1))


@pytest.mark.parametrize("base", sorted(gate.WINDOWS_REFUSED_TERMINALS))
def test_resume_says_why_before_a_session(refused_launches: list[str], base: str) -> None:
    from omnigent import resume_dispatch

    launch: Any = resume_dispatch._dispatch_wrapper
    with pytest.raises(click.ClickException, match="is not available on Windows yet"):
        launch(wrapper=f"{base}-native-ui", server="http://localhost:0", session_id="conv_1")
    assert refused_launches == []
