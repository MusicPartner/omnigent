"""Fork tests: the Copilot SDK and Copilot CLI install specs, probes and readiness.

Covers the leaf module and the patch-registry wrappers around the upstream
harness-install functions. The web install route is covered in
``tests/server/integration/test_fork_hosts_install_copilot.py``.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from omnigent import _platform, cli_config
from omnigent._fork import patches
from omnigent.harness_versions import LatestVersionClient
from omnigent.inner.copilot_cli_agent import is_copilot_command
from omnigent.native.shell import split_command
from omnigent.onboarding import (
    acp_auth,
    copilot_auth,
    copilot_cli_login,
    fork_acp_readiness,
    harness_readiness,
)
from omnigent.onboarding import fork_copilot_install as leaf
from omnigent.onboarding import harness_install as install
from omnigent.onboarding.fork_harness_cli import windows_cli_dirs
from omnigent.onboarding.harness_update import update_harness_cli
from omnigent.windows_prerequisites import winget_argv

patches.install()


@pytest.fixture()
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", True)


@pytest.fixture()
def not_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", False)


def test_sdk_spec_needs_no_path_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda *_args, **_options: 1 / 0)
    spec = leaf.copilot_sdk_install_spec()
    assert spec.display == "GitHub Copilot (SDK)"
    assert spec.package is None


def test_cli_spec_uses_winget_on_windows(windows: None) -> None:
    spec = leaf.copilot_cli_install_spec()
    assert spec.binary == "copilot"
    assert spec.install_command == tuple(winget_argv("install", "GitHub.Copilot"))
    assert spec.install_hint == "winget install GitHub.Copilot"


def test_cli_is_installed_with_npm_off_windows(not_windows: None) -> None:
    spec = leaf.copilot_cli_install_spec()
    assert (spec.package, spec.install_command) == ("@github/copilot", None)
    assert install.harness_install_display("acp:copilot-cli") == ("npm install -g @github/copilot")


@pytest.mark.parametrize("is_windows", [True, False], ids=["windows", "elsewhere"])
def test_server_allowlist_includes_the_cli_on_every_platform(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool
) -> None:
    # A Linux server container must still offer the CLI to a Windows host.
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    assert leaf.fork_installable_harnesses() == frozenset({"copilot", "acp:copilot-cli"})


@pytest.mark.parametrize(
    ("harness", "expected"),
    [
        ("copilot", "copilot"),
        ("acp:copilot-cli", "acp:copilot-cli"),
        ("claude-sdk", None),
    ],
)
def test_install_key_resolves_only_the_copilot_ids_it_may_install(
    harness: str, expected: str | None
) -> None:
    assert leaf.fork_install_key(harness) == expected


def test_upstream_ids_keep_their_install_keys() -> None:
    assert install.ui_install_key("claude") == "anthropic"
    assert "claude" in install.ui_installable_harnesses()
    assert install.ui_install_key("copilot") == "copilot"
    assert "copilot" in install.ui_installable_harnesses()


def test_setup_steps_offer_one_click_install_for_the_sdk() -> None:
    steps = install.ui_setup_steps("copilot")
    assert [(s.kind, s.title, s.action, s.command, s.status_key) for s in steps] == [
        ("install", "Install GitHub Copilot (SDK)", "install", None, "installed"),
        ("auth", "Sign in to GitHub Copilot", "command", "copilot login", "authed"),
    ]


@pytest.mark.parametrize("is_windows", [True, False], ids=["windows", "elsewhere"])
def test_setup_steps_offer_the_cli_install_from_a_server_on_any_platform(
    monkeypatch: pytest.MonkeyPatch, is_windows: bool
) -> None:
    monkeypatch.setattr(_platform, "IS_WINDOWS", is_windows)
    steps = install.ui_setup_steps("acp:copilot-cli")
    assert [(s.kind, s.title, s.action, s.command) for s in steps] == [
        ("install", "Install GitHub Copilot", "install", None),
        ("auth", "Sign in to GitHub Copilot", "command", "copilot login"),
    ]


def test_sdk_install_refuses_a_legacy_install_without_uninstalling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(leaf, "copilot_legacy_sdk_installed", lambda: True)

    def _must_not_install() -> bool:
        raise AssertionError("a legacy install must not be installed over")

    monkeypatch.setattr(leaf, "_install_sdk_extra", _must_not_install)
    result = leaf.install_copilot_sdk_for_host()
    assert result == install.HarnessInstallResult(
        False, "Run `pip uninstall github-copilot-sdk` first, then reinstall"
    )


def test_try_install_routes_the_copilot_sdk_to_the_leaf(monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = install.HarnessInstallResult(True, None)
    monkeypatch.setattr(leaf, "install_copilot_sdk_for_host", lambda **_: sentinel)
    assert install.try_install_harness_cli("copilot") is sentinel


def _must_not_start(*args: object, **_kwargs: object) -> None:
    raise AssertionError(f"a test must not start a process: {args!r}")


def _sdk_host(
    monkeypatch: pytest.MonkeyPatch, *, newest: str | None, after: str, ran: bool = True
) -> list[str]:
    """A host with SDK 2.0.0 whose installer is a stand-in; return what the update did."""
    done: list[str] = []
    installed = ["2.0.0"]

    def upgrade() -> bool:
        done.append("upgrade")
        installed[0] = after
        return ran

    def lookup(_timeout_s: float) -> str:
        if newest is None:
            raise OSError("the package installer did not answer")
        return newest

    monkeypatch.setattr("subprocess.Popen", _must_not_start)
    monkeypatch.setattr(leaf, "newest_copilot_sdk_version", lookup)
    monkeypatch.setattr(leaf, "_upgrade_sdk", upgrade)
    monkeypatch.setattr(leaf, "_forget_loaded_sdk", lambda: done.append("forget"))
    monkeypatch.setattr(leaf, "dist_version", lambda _name: installed[0])
    monkeypatch.setattr(leaf, "copilot_legacy_sdk_installed", lambda: False)
    monkeypatch.setattr(leaf, "copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(leaf, "copilot_sdk_is_installed", lambda: True)
    monkeypatch.setattr("subprocess.run", lambda *_a, **_kw: done.append("runtime"))
    return done


@pytest.mark.parametrize(
    ("newest", "after", "ran", "status", "steps"),
    [
        ("2.1.0", "2.1.0", True, "ok", ["upgrade", "forget", "runtime"]),
        ("2.0.0", "2.0.0", True, "noop", []),
        (None, "2.0.0", True, "noop", []),
        ("2.1.0", "2.0.0", False, "failed", ["upgrade"]),
        ("2.1.0", "2.0.0", True, "failed", ["upgrade", "runtime"]),
    ],
    ids=["older", "current", "check-fails", "update-fails", "version-unchanged"],
)
def test_update_of_the_copilot_sdk(
    monkeypatch: pytest.MonkeyPatch,
    newest: str | None,
    after: str,
    ran: bool,
    status: str,
    steps: list[str],
) -> None:
    done = _sdk_host(monkeypatch, newest=newest, after=after, ran=ran)
    outcome = update_harness_cli(
        "copilot", force=False, running_sessions=0, client=LatestVersionClient()
    )
    assert (outcome.status, done) == (status, steps)


def test_install_gets_the_runtime_when_the_sdk_upgrade_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A host that cannot reach the package index still gets the missing runtime."""
    done = _sdk_host(monkeypatch, newest=None, after="2.0.0", ran=False)
    cached = iter([False, True])
    monkeypatch.setattr(leaf, "copilot_sdk_is_installed", lambda: next(cached))
    assert leaf.install_copilot_sdk_for_host().installed
    assert done == ["upgrade", "runtime"]


@pytest.mark.parametrize(
    ("cached", "answer", "steps"),
    [
        (False, 0, ["asked", "install", "page"]),
        (False, 1, ["asked", "page"]),
        (False, -1, ["asked"]),
        (True, 0, ["page"]),
    ],
    ids=["download", "not-now", "escape", "program-there"],
)
def test_setup_offers_the_program_of_an_sdk_that_is_there(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    cached: bool,
    answer: int,
    steps: list[str],
) -> None:
    done: list[str] = []

    def select(title: str, _options: list[str], **_kwargs: object) -> int:
        offer = title.endswith("Download it now?")
        done.append("asked" if offer else "page")
        return answer if offer else -1

    def download() -> install.HarnessInstallResult:
        done.append("install")
        return install.HarnessInstallResult(True, None)

    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("subprocess.Popen", _must_not_start)
    monkeypatch.setattr("omnigent.onboarding.interactive.select", select)
    monkeypatch.setattr(copilot_auth, "copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(copilot_auth, "gh_cli_github_token", lambda host=None: None)
    monkeypatch.setattr(leaf, "copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(leaf, "copilot_sdk_is_installed", lambda: cached)
    monkeypatch.setattr(leaf, "install_copilot_sdk_for_host", download)

    cli_config._manage_copilot_harness()

    assert done == steps


@pytest.mark.parametrize("has_uv", [True, False], ids=["uv", "pip"])
def test_newest_sdk_is_what_the_package_installer_would_install(
    monkeypatch: pytest.MonkeyPatch, has_uv: bool
) -> None:
    answer = (
        "github-copilot-sdk-next==2.1.0\n"
        if has_uv
        else '{"install": [{"metadata": {"version": "2.1.0"}}]}'
    )
    monkeypatch.setattr("subprocess.Popen", _must_not_start)
    monkeypatch.setattr("shutil.which", lambda _name: "uv" if has_uv else None)
    monkeypatch.setattr(
        "subprocess.run", lambda argv, **_kw: subprocess.CompletedProcess(argv, 0, answer)
    )
    assert leaf.newest_copilot_sdk_version(5) == "2.1.0"


@pytest.mark.parametrize("cached", [False, True])
def test_sdk_probe_reports_installed_version(
    monkeypatch: pytest.MonkeyPatch, cached: bool
) -> None:
    monkeypatch.setattr(leaf, "copilot_sdk_installed", lambda: True)
    monkeypatch.setattr(leaf, "copilot_sdk_is_installed", lambda: cached)
    monkeypatch.setattr(leaf, "dist_version", lambda name: "2.1.0")
    assert install.harness_cli_installed("copilot") is cached
    assert install.harness_cli_version("copilot") == ("2.1.0", None)


def test_sdk_probe_reports_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(leaf, "copilot_sdk_installed", lambda: False)
    assert install.harness_cli_installed("copilot") is False
    assert install.harness_cli_version("copilot") == (None, None)


def test_cli_probe_reports_a_missing_cli(windows: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(leaf, "copilot_cli_path", lambda: None)
    assert install.harness_cli_installed("acp:copilot-cli") is False
    assert install.harness_cli_version("acp:copilot-cli") == (None, None)
    assert install.missing_harness_cli("acp:copilot-cli") is not None


def _config(monkeypatch: pytest.MonkeyPatch, *agents: dict[str, object]) -> None:
    config: dict[str, object] = {"acp": {"agents": list(agents)}} if agents else {}
    monkeypatch.setattr(acp_auth, "load_config", lambda: config)


def _cli(monkeypatch: pytest.MonkeyPatch, path: str | None) -> None:
    monkeypatch.setattr(install, "_harness_cli_version_string", lambda *_a, **_kw: "1.0.129")
    monkeypatch.setattr(leaf, "copilot_cli_path", lambda: path)
    monkeypatch.setattr(copilot_cli_login, "copilot_program_login", lambda: "login")


def _installed_cli(folder: Path) -> str:
    program = folder / "copilot.exe"
    program.touch(mode=0o755)
    return str(program)


@pytest.mark.parametrize("installed", [False, True], ids=["missing", "installed"])
def test_a_windows_host_reports_the_cli_without_a_config_block(
    windows: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, installed: bool
) -> None:
    _config(monkeypatch)
    _cli(monkeypatch, _installed_cli(tmp_path) if installed else None)

    harnesses = leaf.fork_readiness({"acp": False, "claude": True})

    assert harnesses == {
        "acp": installed,
        "acp:copilot-cli": installed or "binary-missing",
        "claude": True,
        # The server then refuses an agent that names no ACP agent.
        **({"no-configured-agent:acp": True} if installed else {}),
    }
    assert "no-configured-agent:acp" not in leaf.fork_readiness({"acp": True})
    # An older server sends only "acp" for the launch check.
    for harness in ("acp", "acp:copilot-cli"):
        assert harness_readiness.harness_is_configured(harness) is installed


def test_another_host_reports_the_cli_in_the_same_way(
    not_windows: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _config(monkeypatch)
    _cli(monkeypatch, None)
    # A list without it would leave the web to guess.
    missing = {"claude": True, "acp:copilot-cli": "binary-missing"}
    assert leaf.fork_readiness({"claude": True}) == missing
    assert acp_auth.acp_file_mentions_map({}) == {"acp:copilot-cli": True}
    _cli(monkeypatch, _installed_cli(tmp_path))
    assert leaf.fork_readiness({"claude": True}) == {"claude": True, "acp:copilot-cli": True}


def test_the_built_in_agent_starts_the_installed_cli(
    windows: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _config(monkeypatch)
    _cli(monkeypatch, "/opt/Git Hub/copilot.exe")

    agent = acp_auth.resolve_acp_agent("copilot-cli")

    assert agent is not None
    assert agent.name == "Copilot ACP"
    assert split_command(agent.command, windows=os.name == "nt") == [
        "/opt/Git Hub/copilot.exe",
        "--acp",
    ]
    assert is_copilot_command(agent.command)
    assert acp_auth.acp_file_mentions_map({}) == {"acp:copilot-cli": True}
    assert acp_auth.resolve_acp_agent("other") is None
    # ``omni setup`` saves this list back to the config, so the built-in entry stays out.
    assert acp_auth.acp_agents() == []


def test_an_entry_in_the_config_wins(windows: None, monkeypatch: pytest.MonkeyPatch) -> None:
    entry = {"name": "Copilot CLI", "command": "/opt/mine/copilot --acp"}
    _config(monkeypatch, {**entry, "workspace_file_mentions": False})
    _cli(monkeypatch, "C:/copilot.exe")
    monkeypatch.setattr(fork_acp_readiness, "resolve_cli_binary", lambda name, **_kw: None)

    agent = acp_auth.resolve_acp_agent("copilot-cli")

    assert agent is not None and agent.command == "/opt/mine/copilot --acp"
    assert leaf.fork_readiness({}) == {"acp:copilot-cli": "binary-missing"}
    assert harness_readiness.harness_is_configured("acp:copilot-cli") is False
    monkeypatch.setattr(
        fork_acp_readiness, "resolve_cli_binary", lambda name, **_kw: f"C:/{name}.exe"
    )
    assert leaf.fork_readiness({}) == {"acp:copilot-cli": True}


def test_a_host_without_the_cli_has_no_built_in_agent_to_start(
    windows: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The other agent makes the bare "acp" launch check pass, so the slug lookup must refuse.
    _config(monkeypatch, {"name": "Other", "command": "other-agent"})
    _cli(monkeypatch, None)
    assert acp_auth.resolve_acp_agent("copilot-cli") is None


def test_the_vscode_launcher_is_not_an_installed_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "copilot.exe" if os.name == "nt" else "copilot"
    launcher, cli = tmp_path / "copilot-shim", tmp_path / "cli"
    for folder in (launcher, cli):
        folder.mkdir()
        (folder / name).write_text("")
        (folder / name).chmod(0o755)
    monkeypatch.setattr(_platform, "_cli_fallback_dirs", tuple)

    assert leaf.copilot_cli_path(str(launcher)) is None
    found = leaf.copilot_cli_path(os.pathsep.join([str(launcher), str(cli)]))
    assert found is not None and Path(found).parent == cli


def test_a_cli_in_wingets_package_folder_is_found(tmp_path: Path) -> None:
    package = tmp_path / "Microsoft" / "WinGet" / "Packages" / "GitHub.Copilot_Source_1"
    package.mkdir(parents=True)
    assert package in windows_cli_dirs({"LOCALAPPDATA": str(tmp_path)}, tmp_path)
