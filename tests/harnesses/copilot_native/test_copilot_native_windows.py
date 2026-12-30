"""The native Copilot terminal starts and takes messages on Windows."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path

import pytest

from omnigent._fork import copilot_native_windows
from omnigent.harnesses.copilot_native import bridge, forwarder, main
from tests.harnesses.copilot_native.test_state_fork import _Mirror, _recording

pytestmark = pytest.mark.windows_only


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "copilot-native"
    monkeypatch.setattr(bridge, "_BRIDGE_ROOT", root)
    return root


def _grant_everyone(path: Path, *, inherit: bool = True) -> None:
    rights = "(OI)(CI)F" if inherit else "F"
    subprocess.run(
        ["icacls", str(path), "/grant", f"*S-1-1-0:{rights}"], check=True, capture_output=True
    )


def _readers(path: Path) -> str:
    return subprocess.run(
        ["icacls", str(path)], check=True, capture_output=True, text=True, errors="replace"
    ).stdout


def test_the_bridge_folders_and_the_token_are_private(root: Path) -> None:
    session = root / "session"
    bridge.prepare_bridge_files(session)
    bridge.write_mcp_bridge_config(session)
    for path in (root, session, session / "bridge.json"):
        # One "name:(rights)" entry: the user's own.
        assert _readers(path).count(":(") == 1, path


def test_an_own_folder_open_to_others_is_closed_and_keeps_its_content(root: Path) -> None:
    """As Claude Code's: running sessions live in it."""
    session = root / "session"
    bridge._ensure_dir(root)
    (session / "copilot-plugin").mkdir(parents=True)
    names = ("bridge.json", "copilot-plugin/hooks.json")
    for name in names:
        (session / name).write_text('{"token": "kept"}', encoding="utf-8")
        _grant_everyone(session / name, inherit=False)
    _grant_everyone(session)
    assert not bridge._is_owner_only(session)
    bridge.write_mcp_bridge_config(session)
    assert bridge._is_owner_only(root) and bridge._is_owner_only(session)
    for name in names:
        assert (session / name).read_text(encoding="utf-8") == '{"token": "kept"}'
        assert _readers(session / name).count(":(") == 1


def test_the_terminals_address_is_not_written_to_a_file_of_another_account(
    root: Path, tmp_path: Path
) -> None:
    """Upstream writes it through a fixed name, which a planted hard link can take."""
    session = root / "session"
    bridge._ensure_dir(root)
    (session / "copilot-plugin").mkdir(parents=True)
    theirs = tmp_path / "theirs"
    theirs.write_text("theirs", encoding="utf-8")
    _grant_everyone(theirs, inherit=False)
    for name in ("tmux.json.tmp", "bridge.json.tmp", "copilot-plugin/hooks.json"):
        (session / name).hardlink_to(theirs)
    _grant_everyone(session)

    bridge.write_mcp_bridge_config(session)
    bridge.write_tmux_target(session, socket_path=Path("shared"), tmux_target="one:0.0")

    for name in ("tmux.json", "bridge.json"):
        assert (session / name).stat().st_nlink == 1
        assert _readers(session / name).count(":(") == 1
    assert theirs.read_text(encoding="utf-8") == "theirs"
    assert list((session / "copilot-plugin").iterdir()) == []


def test_a_file_that_another_account_still_holds_open_does_not_become_the_address(
    root: Path,
) -> None:
    from omnigent import windows_reparse as handles

    session = root / "session"
    bridge._ensure_dir(root)
    session.mkdir()
    planted = session / "tmux.json.tmp"
    planted.write_text("", encoding="utf-8")
    _grant_everyone(session)
    held = handles.create_file_fd(
        planted, handles.GENERIC_WRITE, handles.SHARE_ALL, handles.OPEN_EXISTING, 0
    )
    try:
        bridge.prepare_bridge_files(session)
        bridge.write_tmux_target(session, socket_path=Path("shared"), tmux_target="one:0.0")
        os.write(held, b'{"socket_path": "shared", "tmux_target": "two:0.0"}'.ljust(200))
    finally:
        os.close(held)

    info = bridge.read_tmux_info(session)
    assert info is not None and info["tmux_target"] == "one:0.0"


def test_a_planted_junction_does_not_lead_the_mirror_out_of_the_folder(
    root: Path, tmp_path: Path
) -> None:
    import _winapi

    session = root / "session"
    bridge._ensure_dir(root)
    session.mkdir()
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    (theirs / "file").write_text("theirs", encoding="utf-8")
    _winapi.CreateJunction(str(theirs), str(session / "subagents"))
    _grant_everyone(session)

    bridge.prepare_bridge_files(session)
    forwarder._write_state(session / "subagents", forwarder._ForwardState(offset=1))

    assert [path.name for path in theirs.iterdir()] == ["file"]
    assert (session / "subagents" / forwarder._STATE_FILE).is_file()


def test_planted_counts_are_made_again_and_nothing_is_posted_twice(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mirror = _Mirror(tmp_path, monkeypatch)
    mirror.bridge_dir = session = root / "session"
    bridge.prepare_bridge_files(session)
    old = _recording("three_tool_rounds")
    mirror.launch(old)
    counted = forwarder._read_state(session).input_tokens
    assert counted
    planted = forwarder._ForwardState(seen_uuids=["made-up"])
    (session / forwarder._STATE_FILE).write_text(json.dumps(asdict(planted)), encoding="utf-8")
    _grant_everyone(session)
    mirror.restart_runner()

    bridge.prepare_bridge_files(session)

    assert mirror.launch(old) == []
    assert forwarder._read_state(session).input_tokens == counted


def test_nothing_of_a_sub_agent_is_posted_twice_after_its_position_is_removed(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.harnesses.copilot_native.test_subagents_fork import _RECORDS, _Session

    chat = _Session(tmp_path, monkeypatch)
    chat.bridge_dir = session = root / "session"
    bridge.prepare_bridge_files(session)
    before = {name: list(posts) for name, posts in chat.launch(_RECORDS).items()}
    assert len(before) > 1 and (session / "subagents").is_dir()
    _grant_everyone(session)

    bridge.prepare_bridge_files(session)

    assert not (session / "subagents").exists()
    assert chat.launch(_RECORDS) == before


def test_an_open_root_is_closed_and_keeps_the_running_sessions(root: Path) -> None:
    running = root / "running"
    bridge.write_mcp_bridge_config(running)
    token = (running / "bridge.json").read_bytes()
    _grant_everyone(root)
    assert not bridge._is_owner_only(root)
    bridge.write_mcp_bridge_config(root / "session")
    assert bridge._is_owner_only(root)
    assert sorted(path.name for path in root.iterdir()) == ["running", "session"]
    assert (running / "bridge.json").read_bytes() == token


def test_an_empty_open_root_is_replaced(root: Path) -> None:
    root.mkdir()
    _grant_everyone(root)
    bridge.prepare_bridge_files(root / "session")
    assert bridge._is_owner_only(root)


def test_a_private_folder_keeps_its_content(root: Path) -> None:
    session = root / "session"
    bridge.write_mcp_bridge_config(session)
    token = (session / "bridge.json").read_bytes()
    bridge.write_mcp_bridge_config(session)
    assert (session / "bridge.json").read_bytes() == token


def _session_of_another_account(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A session's folder with a planted token, which another account made first."""
    from omnigent.inner import windows_private_path

    session = root / "session"
    bridge._ensure_dir(root)
    session.mkdir()
    (session / "bridge.json").write_text('{"token": "planted"}', encoding="utf-8")
    _grant_everyone(session)
    theirs = session.stat().st_ino
    monkeypatch.setattr(
        windows_private_path, "owned_by_this_user", lambda path: path.stat().st_ino != theirs
    )
    return session


def test_a_folder_of_another_account_is_moved_aside_and_the_start_goes_on(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _session_of_another_account(root, monkeypatch)
    bridge.write_mcp_bridge_config(session)
    assert bridge._is_owner_only(session)
    assert "planted" not in (session / "bridge.json").read_text(encoding="utf-8")
    (aside,) = root.glob("session.old-*")
    assert "planted" in (aside / "bridge.json").read_text(encoding="utf-8")
    assert len(list(root.iterdir())) == 2


def test_a_folder_of_another_account_that_cannot_move_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _session_of_another_account(root, monkeypatch)
    with (session / "bridge.json").open(encoding="utf-8"):
        with pytest.raises(RuntimeError, match="Other accounts could have written to"):
            bridge.write_mcp_bridge_config(session)
    assert [path.name for path in root.iterdir()] == ["session"]


def test_a_drive_without_access_rights_is_named(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl

    def unsupported(*_args: object, **_options: object) -> None:
        raise OSError("no ACLs here")

    session = _session_of_another_account(root, monkeypatch)
    monkeypatch.setattr(_WindowsOwnerAcl, "verify", unsupported)
    with pytest.raises(RuntimeError, match="Set OMNIGENT_DATA_DIR to a folder on an NTFS drive"):
        copilot_native_windows._make_private(session)
    assert [path.name for path in root.iterdir()] == ["session"]


def test_ownership_is_read_from_the_folder(tmp_path: Path) -> None:
    from omnigent.inner.windows_private_path import owned_by_this_user

    assert owned_by_this_user(tmp_path)
    # Owned by the system's installer account on every Windows host.
    assert not owned_by_this_user(Path(os.environ["SYSTEMROOT"]) / "System32")


@pytest.mark.parametrize("linked", ["root", "session"])
def test_a_junction_is_refused(root: Path, tmp_path: Path, linked: str) -> None:
    import _winapi

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = root
    if linked == "session":
        root.mkdir(mode=0o700)
        link = root / "session"
        bridge._ensure_dir(root)
    _winapi.CreateJunction(str(elsewhere), str(link))
    with pytest.raises(RuntimeError, match="Other accounts could have written to"):
        bridge.prepare_bridge_files(root / "session")
    assert list(elsewhere.iterdir()) == []


def test_each_paste_is_loaded_into_its_own_session(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **_options: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv[3:])
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    for name in ("one", "two"):
        session = root / name
        bridge.prepare_bridge_files(session)
        bridge.write_tmux_target(session, socket_path=Path("shared"), tmux_target=f"{name}:0.0")
        bridge._run_tmux("shared", "load-buffer", "-b", "buffer", str(session / "paste.bin"))
    assert calls == [
        ["load-buffer", "-b", "buffer", "-t", f"{name}:0.0", str(root / name / "paste.bin")]
        for name in ("one", "two")
    ]


def test_the_pane_is_read_as_utf8_whatever_the_code_page(tmp_path: Path) -> None:
    pane = "❯ Grüße 日本語"
    # The "socket" is a script: ``python -S <script> capture-pane ...`` plays the multiplexer.
    script = tmp_path / "mux.py"
    script.write_text(
        f"import sys\nsys.stdout.buffer.write({pane!r}.encode() + b'\\xff')\n", encoding="utf-8"
    )
    probe = (
        "import sys\n"
        "from omnigent.harnesses.copilot_native import bridge\n"
        "from omnigent.native import windows_mux_shim\n"
        "windows_mux_shim.terminal_mux_program = lambda windows: sys.executable\n"
        "assert not sys.flags.utf8_mode\n"
        "print(ascii(bridge._capture_pane(sys.argv[1], 'cop:0.0')))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe, str(script)],
        env={**os.environ, "PYTHONUTF8": "0"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ascii(pane + "\N{REPLACEMENT CHARACTER}")


def test_the_relay_gets_a_windows_temp_folder(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TMPDIR", raising=False)
    entry = bridge.build_mcp_server_entry(root / "session", python_executable="python")
    assert entry["env"]["TMPDIR"] == tempfile.gettempdir()


def test_the_installed_cli_is_chosen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from omnigent.onboarding import fork_copilot_install

    installed = str(tmp_path / "copilot.exe")
    monkeypatch.setattr(fork_copilot_install, "copilot_cli_path", lambda: installed)
    monkeypatch.setattr(shutil, "which", lambda name, *_a, **_k: rf"C:\editor\{name}.bat")
    monkeypatch.delenv(main._COPILOT_PATH_ENV, raising=False)
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(tmp_path))
    assert main.resolve_copilot_executable() == installed
    # A command the user configured wins, and the variable wins over the file.
    (tmp_path / "config.yaml").write_text("harness: {copilot-native: {command: filed-copilot}}\n")
    assert main.resolve_copilot_executable() == r"C:\editor\filed-copilot.bat"
    monkeypatch.setenv(main._COPILOT_PATH_ENV, "my-copilot")
    assert main.resolve_copilot_executable() == r"C:\editor\my-copilot.bat"


_READER = """
import ctypes, json, pathlib, sys
kernel = ctypes.windll.kernel32
kernel.GetStdHandle.restype = ctypes.c_void_p
kernel.SetConsoleMode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
assert kernel.SetConsoleMode(kernel.GetStdHandle(-10), 0x0200)
output = pathlib.Path(sys.argv[1])
def show(text):
    composer = " \\u276f " + text + "\\n\\u2579" + "\\u2580" * 20
    sys.stdout.write("\\x1b[2J\\x1b[H\\x1b[?2004h" + composer + "\\n / commands")
    sys.stdout.flush()
show("")
received = b""
while not (b"\\x1b[201~" in received and received.endswith(b"\\x11")):
    received += sys.stdin.buffer.read(1)
    if received.endswith(b"\\x1b[201~"):
        show("[Paste]")
pending = output.with_suffix(".tmp")
pending.write_text(json.dumps(received.decode("utf-8")), encoding="utf-8")
pending.replace(output)
sys.stdin.buffer.read(1)
"""


@pytest.mark.skipif(shutil.which("psmux") is None, reason="psmux not installed")
async def test_messages_reach_their_own_pane_on_a_shared_socket(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.native.mux import terminal_mux_command

    monkeypatch.setenv("PSMUX_DATA_DIR", str(tmp_path / "psmux-data"))
    monkeypatch.setenv("PSMUX_NO_WARM", "1")
    for name in ("TMUX", "TMUX_PANE", "PSMUX_TARGET_SESSION", "PSMUX_TARGET_FULL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(bridge, "_PASTE_COMMIT_TIMEOUT_S", 0.0)
    socket = tmp_path / "psmux.sock"
    mux = terminal_mux_command(str(socket), windows=True)
    reader = tmp_path / "reader.py"
    reader.write_text(_READER, encoding="utf-8")
    messages = {"one": "Grüße an eins", "two": "日本語\nfor two"}
    try:
        for name in messages:
            child = [sys.executable, "-I", "-u", str(reader), str(tmp_path / f"{name}.json")]
            subprocess.run(
                [*mux, "new-session", "-d", "-s", name, "-x", "120", "-y", "40", "--", *child],
                check=True,
                capture_output=True,
                timeout=30,
            )
            bridge.prepare_bridge_files(root / name)
            bridge.write_tmux_target(root / name, socket_path=socket, tmux_target=name)
        for name in messages:
            assert await asyncio.to_thread(bridge.wait_for_ready, root / name)
        await asyncio.gather(
            *(
                asyncio.to_thread(bridge.inject_user_message, root / name, content=content)
                for name, content in messages.items()
            )
        )
        for name, content in messages.items():
            output = tmp_path / f"{name}.json"
            for _ in range(100):
                if output.exists():
                    break
                await asyncio.sleep(0.1)
            pasted = json.loads(output.read_text(encoding="utf-8"))
            body = pasted.partition("\x1b[200~")[2].partition("\x1b[201~")[0]
            assert body.replace("\r", "\n").rstrip("\n") == content
    finally:
        for name in messages:
            subprocess.run(
                [*mux, "kill-session", "-t", name], check=False, capture_output=True, timeout=30
            )
