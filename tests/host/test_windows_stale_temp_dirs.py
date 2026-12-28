"""The host removes temp dirs that dead runners left behind, and never a live runner's."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent.host import windows_stale_temp_dirs as sweep
from omnigent.runner.identity import RUNNER_ID_ENV_VAR

_NOW = 1_000_000.0
_OLD = _NOW - 2 * sweep.STALE_AFTER_S
_RECENT = _NOW - 60.0


def _make_dir(root: Path, name: str, *, mtime: float) -> Path:
    directory = root / name
    directory.mkdir()
    (directory / "file.txt").write_text("x", encoding="utf-8")
    os.utime(directory / "file.txt", (mtime, mtime))
    os.utime(directory, (mtime, mtime))
    return directory


def _process(*cmdline: str, environ: dict[str, str] | None = None) -> sweep.LiveProcess:
    return sweep.LiveProcess(cmdline=cmdline, environ=environ if environ is not None else {})


def _run(root: Path, *table: sweep.LiveProcess, **kwargs: object) -> int:
    return sweep.sweep_stale_temp_dirs(root, now=_NOW, processes=lambda: list(table), **kwargs)  # type: ignore[arg-type]


def test_old_dirs_of_dead_runners_are_removed_and_other_dirs_stay(tmp_path: Path) -> None:
    specs = _make_dir(tmp_path, "runner-specs-runner_dead-ab12cd34", mtime=_OLD)
    osenv = _make_dir(tmp_path, "omnigent-osenv-ab12cd34", mtime=_OLD)
    skills = _make_dir(tmp_path, "omnigent-codex-skills-ab12cd34", mtime=_OLD)
    policy = _make_dir(tmp_path, "omnigent-copilot-policy-ab12cd34", mtime=_OLD)
    title = _make_dir(tmp_path, "omnigent-codex-title-ab12cd34", mtime=_OLD)
    unrelated = _make_dir(tmp_path, "other-tool-ab12cd34", mtime=_OLD)
    (tmp_path / "omnigent-osenv-file").write_text("x", encoding="utf-8")

    assert _run(tmp_path, _process("python.exe", "-m", "something_else")) == 5

    removed = (specs, osenv, skills, policy, title)
    assert not any(directory.exists() for directory in removed)
    assert unrelated.exists()
    assert (tmp_path / "omnigent-osenv-file").exists()


def test_recent_dirs_are_kept_without_reading_the_process_table(tmp_path: Path) -> None:
    fresh = _make_dir(tmp_path, "omnigent-osenv-fresh", mtime=_RECENT)
    # A recent child keeps an old-looking directory alive.
    busy = _make_dir(tmp_path, "omnigent-osenv-busy", mtime=_OLD)
    os.utime(busy / "file.txt", (_RECENT, _RECENT))

    def table() -> list[sweep.LiveProcess]:
        raise AssertionError("no directory is old enough to need an owner check")

    assert sweep.sweep_stale_temp_dirs(tmp_path, now=_NOW, processes=table) == 0
    assert fresh.exists() and busy.exists()


def test_a_dir_named_by_a_live_process_is_kept(tmp_path: Path) -> None:
    by_cmdline = _make_dir(tmp_path, "omnigent-osenv-cmd", mtime=_OLD)
    by_environ = _make_dir(tmp_path, "omnigent-codex-skills-env", mtime=_OLD)
    unused = _make_dir(tmp_path, "omnigent-osenv-unused", mtime=_OLD)
    plugin = _make_dir(tmp_path, "omnigent-copilot-policy-in_use", mtime=_OLD)

    removed = _run(
        tmp_path,
        # A short 8.3 temp path still names the unique directory.
        _process("helper.exe", "--config-file", f"C:\\Temp\\{by_cmdline.name}\\cfg.json"),
        _process("codex.exe", environ={"CODEX_HOME": str(by_environ).upper()}),
        _process("copilot.exe", "--acp", "--plugin-dir", str(plugin)),
    )

    assert removed == 1
    assert by_cmdline.exists() and by_environ.exists() and plugin.exists()
    assert not unused.exists()


def test_the_settings_a_dead_claude_sdk_session_left_are_removed(tmp_path: Path) -> None:
    """They can hold the key of the project's connection."""
    running, dead, plain_key = (
        _make_dir(tmp_path, f"omnigent-claude-key-{name}", mtime=_OLD) for name in "abc"
    )
    for folder, text in ((running, '{"env":{}}'), (dead, '{"env":{}}'), (plain_key, "sk-x")):
        (folder / "key").write_text(text, encoding="utf-8")
        os.utime(folder / "key", (_OLD, _OLD))
        os.utime(folder, (_OLD, _OLD))

    assert _run(tmp_path, _process("claude.exe", "--settings", str(running / "key"))) == 1
    assert running.exists() and not dead.exists()
    # Claude's command line has the path of a plain key only in base64, so it may be in use.
    assert plain_key.exists()


@pytest.mark.windows_only
def test_a_plain_key_is_removed_once_its_session_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import omnigent.cli  # noqa: F401  (installs the fork patches)
    from omnigent.inner.claude_sdk_key_file import PrivateStaticKeyFile

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    running, killed, unrecorded, closed = (PrivateStaticKeyFile("sk-x") for _ in range(4))
    # Not made by us: its rights let others in.
    foreign = tmp_path / "omnigent-claude-key-foreign"
    foreign.mkdir()
    for folder in (killed.directory, foreign):
        (folder / "owner.pid").write_text("999999999\npid_ns=none\n", encoding="utf-8")
    (unrecorded.directory / "owner.pid").unlink()
    closed.close()
    assert not closed.directory.exists()

    # A recent key stays, whoever made it.
    assert sweep.sweep_stale_temp_dirs(tmp_path, processes=list) == 0
    later = time.time() + 2 * sweep.STALE_AFTER_S
    assert sweep.sweep_stale_temp_dirs(tmp_path, now=later, processes=list) == 1
    assert not killed.directory.exists()
    assert all(path.exists() for path in (running.path, unrecorded.path, foreign))


def test_a_runner_spec_cache_is_kept_while_its_runner_id_is_running(tmp_path: Path) -> None:
    live = _make_dir(tmp_path, "runner-specs-runner_live-ab12cd34", mtime=_OLD)
    dead = _make_dir(tmp_path, "runner-specs-runner_dead-ab12cd34", mtime=_OLD)

    removed = _run(
        tmp_path,
        _process("python.exe", "-m", "omnigent", environ={RUNNER_ID_ENV_VAR: "runner_live"}),
    )

    assert removed == 1
    assert live.exists() and not dead.exists()


def test_runner_id_may_contain_dashes(tmp_path: Path) -> None:
    live = _make_dir(tmp_path, "runner-specs-runner-a-b-ab12cd34", mtime=_OLD)
    assert _run(tmp_path, _process("python.exe", environ={RUNNER_ID_ENV_VAR: "runner-a-b"})) == 0
    assert live.exists()


def test_nothing_is_removed_when_a_possible_runner_cannot_be_inspected(tmp_path: Path) -> None:
    old = _make_dir(tmp_path, "omnigent-osenv-old", mtime=_OLD)
    unreadable = sweep.LiveProcess(cmdline=("python.exe", "-m", "omnigent"), environ=None)
    system = sweep.LiveProcess(cmdline=(), environ=None)

    assert _run(tmp_path, system, unreadable) == 0
    assert old.exists()
    # A process with no command line (a protected system process) cannot be a runner.
    assert _run(tmp_path, system) == 1


def test_terminal_dirs_with_a_live_owner_claim_are_kept(tmp_path: Path) -> None:
    owned = _make_dir(tmp_path, "omnigent-terminal-owned", mtime=_OLD)
    orphan = _make_dir(tmp_path, "omnigent-terminal-orphan", mtime=_OLD)

    removed = _run(tmp_path, terminal_owner_is_live=lambda directory: directory == owned)

    assert removed == 1
    assert owned.exists() and not orphan.exists()


def test_a_symlinked_dir_is_not_followed(tmp_path: Path) -> None:
    target = _make_dir(tmp_path, "real-target", mtime=_OLD)
    link = tmp_path / "omnigent-osenv-link"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        return  # symlinks need a privilege on Windows
    assert _run(tmp_path) == 0
    assert (target / "file.txt").exists()


def _bridge(root: Path, name: str, *, pid: str = "4242", mtime: float = _OLD) -> Path:
    directory = root / name
    directory.mkdir(parents=True)
    marker = directory / "owner.pid"
    marker.write_text(pid, encoding="utf-8")
    os.utime(marker, (mtime, mtime))
    return directory


def test_bridge_dir_holding_only_a_dead_owner_marker_is_removed(tmp_path: Path) -> None:
    empty = _bridge(tmp_path, "sess_empty")
    with_state = _bridge(tmp_path, "sess_state")
    (with_state / "bridge.json").write_text("{}", encoding="utf-8")
    live_owner = _bridge(tmp_path, "sess_live", pid="7")
    recent = _bridge(tmp_path, "sess_recent", mtime=_RECENT)
    garbled = _bridge(tmp_path, "sess_garbled", pid="not-a-pid")
    (tmp_path / ".locks").mkdir()

    removed = sweep.sweep_empty_bridge_dirs(tmp_path, now=_NOW, process_alive=lambda pid: pid == 7)

    assert removed == 1
    assert not empty.exists()
    assert all(path.exists() for path in (with_state, live_owner, recent, garbled))


def test_bridge_dir_skipped_while_its_preparation_lock_is_held(tmp_path: Path) -> None:
    from omnigent.native.native_bridge_common import bridge_dir_preparation_lock

    preparing = _bridge(tmp_path, "sess_preparing")
    with bridge_dir_preparation_lock(preparing):
        assert (
            sweep.sweep_empty_bridge_dirs(tmp_path, now=_NOW, process_alive=lambda _: False) == 0
        )
    assert preparing.exists()


def test_reap_removes_only_copilot_bridge_dirs_without_a_read_position(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.harnesses.copilot_native import bridge, forwarder

    old, recent = time.time() - 2 * sweep.STALE_AFTER_S, time.time()
    (tmp_path / "temp").mkdir()
    bridges = tmp_path / "copilot-native"
    bridges.mkdir()
    leftover = _make_dir(bridges, "a1", mtime=old)
    kept = [
        _make_dir(bridges, name, mtime=mtime)
        for name, mtime in (("b2", recent), ("c3", old), ("d4", old), (".locks", old))
    ]
    in_use, resumable = kept[1], kept[2]
    (resumable / forwarder._STATE_FILE).write_text("{}", encoding="utf-8")
    os.utime(resumable / forwarder._STATE_FILE, (old, old))
    os.utime(resumable, (old, old))
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", bridges)
    monkeypatch.setattr(
        sweep, "read_live_processes", lambda: [_process("copilot.exe", str(in_use / "mcp.json"))]
    )

    assert sweep.reap_stale_runner_temp() == 1
    assert not leftover.exists()
    assert all(directory.exists() for directory in kept)


def test_a_dir_taken_back_while_the_process_table_is_read_is_kept(tmp_path: Path) -> None:
    touched = _make_dir(tmp_path, "a1", mtime=_OLD)
    claimed = _make_dir(tmp_path, "b2", mtime=_OLD)
    leftover = _make_dir(tmp_path, "c3", mtime=_OLD)
    taken: list[Path] = []

    def table() -> list[sweep.LiveProcess]:
        os.utime(touched / "file.txt", (_RECENT, _RECENT))
        taken.append(claimed)
        return []

    removed = sweep.sweep_stale_temp_dirs(
        tmp_path, now=_NOW, processes=table, is_candidate=lambda entry: entry not in taken
    )

    assert removed == 1
    assert touched.exists() and claimed.exists() and not leftover.exists()


def test_reap_sweeps_the_temp_folder_and_the_codex_bridge_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.harnesses.codex_native import bridge as codex_bridge
    from omnigent.harnesses.copilot_native import bridge as copilot_bridge

    temp = tmp_path / "temp"
    temp.mkdir()
    stale = _make_dir(temp, "omnigent-osenv-stale", mtime=time.time() - 2 * sweep.STALE_AFTER_S)
    bridges = tmp_path / "codex-native"
    empty = _bridge(
        bridges, "sess_empty", pid="999999999", mtime=time.time() - 2 * sweep.STALE_AFTER_S
    )
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp))
    monkeypatch.setattr(codex_bridge, "bridge_root", lambda: bridges)
    monkeypatch.setattr(copilot_bridge, "_BRIDGE_ROOT", tmp_path / "missing")
    monkeypatch.setattr(sweep, "read_live_processes", list)

    assert sweep.reap_stale_runner_temp() == 2
    assert not stale.exists() and not empty.exists()


def test_reap_removes_the_home_and_the_login_key_of_a_crashed_codex_sdk_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.harnesses.copilot_native import bridge as copilot_bridge
    from omnigent.inner import codex_staging, codex_windows_mcp_login
    from omnigent.inner.windows_links import link_entry

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(copilot_bridge, "_BRIDGE_ROOT", tmp_path / "missing")
    logins = tmp_path / "logins"
    logins.mkdir()
    (logins / "mcp_oauth.age").write_text("login")
    homes = codex_staging.codex_home_staging_root()
    crashed, running = (
        _make_dir(homes, codex_staging.CODEX_HOME_PREFIX + name, mtime=time.time())
        for name in "ab"
    )
    assert link_entry(crashed / "secrets", logins)
    later = time.time() + 2 * sweep.STALE_AFTER_S
    monkeypatch.setattr(sweep, "time", SimpleNamespace(time=lambda: later))
    codex = _process("codex.exe", environ={"CODEX_HOME": str(running)})
    monkeypatch.setattr(sweep, "read_live_processes", lambda: [codex])
    pruned: list[bool] = []
    monkeypatch.setattr(
        codex_windows_mcp_login,
        "prune_shared_mcp_logins",
        lambda: pruned.append(crashed.exists()),
    )

    assert sweep.reap_stale_runner_temp() == 1
    assert running.exists() and pruned == [False]
    assert (logins / "mcp_oauth.age").read_text() == "login"


def test_missing_roots_are_ignored(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    assert sweep.sweep_stale_temp_dirs(missing, processes=list) == 0
    assert sweep.sweep_empty_bridge_dirs(missing, process_alive=lambda _: False) == 0
