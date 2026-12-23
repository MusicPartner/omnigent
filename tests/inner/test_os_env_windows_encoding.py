"""Agent file tools and shell output keep UTF-8, cp1252 and OEM text intact."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from omnigent import windows_text, workspace_fs
from omnigent.inner import os_env
from omnigent.inner.windows_os_text import wrap_run_isolated
from tests.inner.test_os_env import _helper_env

SWEDISH = "Räksmörgås åäö"
REPLACEMENT = chr(0xFFFD)


@pytest.fixture(autouse=True)
def _cmd_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests decode cmd.exe output; Windows otherwise runs PowerShell."""
    from omnigent.inner import windows_os_shell

    monkeypatch.setattr(windows_os_shell, "native_powershell", lambda: None)


def test_cp1252_edit_keeps_bytes_and_encoding(tmp_path: Path) -> None:
    target = tmp_path / "ansi.txt"
    target.write_bytes(f"{SWEDISH}\nline2 foo\n".encode("cp1252"))
    result = os_env._edit_impl(target, "foo", "x", None)
    assert result.get("replacements") == 1, result
    assert target.read_bytes() == f"{SWEDISH}\nline2 x\n".encode("cp1252")


def test_lf_file_stays_lf_after_edit_and_write(tmp_path: Path) -> None:
    target = tmp_path / "lf.txt"
    target.write_bytes(b"one\ntwo foo\n")
    os_env._edit_impl(target, "foo", "bar", None)
    assert target.read_bytes() == b"one\ntwo bar\n"
    os_env._write_impl(target, "a\nb\n")
    assert target.read_bytes() == b"a\nb\n"


def test_crlf_and_bom_are_preserved(tmp_path: Path) -> None:
    target = tmp_path / "bom.txt"
    target.write_bytes(b"\xef\xbb\xbf" + f"{SWEDISH}\r\nfoo\r\n".encode())
    os_env._edit_impl(target, "foo", "bar", None)
    assert target.read_bytes() == b"\xef\xbb\xbf" + f"{SWEDISH}\r\nbar\r\n".encode()
    os_env._write_impl(target, "x\ny\n")
    assert target.read_bytes() == b"\xef\xbb\xbfx\r\ny\r\n"


def test_new_file_is_utf8_lf_unless_content_has_crlf(tmp_path: Path) -> None:
    os_env._write_impl(tmp_path / "new.txt", f"{SWEDISH}\nx\n")
    assert (tmp_path / "new.txt").read_bytes() == f"{SWEDISH}\nx\n".encode()
    os_env._write_impl(tmp_path / "crlf.txt", "a\r\nb\r\n")
    assert (tmp_path / "crlf.txt").read_bytes() == b"a\r\nb\r\n"


def test_unencodable_edit_is_an_error_and_leaves_the_file(tmp_path: Path) -> None:
    target = tmp_path / "ansi.txt"
    original = f"{SWEDISH} foo\n".encode("cp1252")
    target.write_bytes(original)
    result = os_env._edit_impl(target, "foo", chr(0x4E2D), None)
    assert "cp1252" in result["error"]
    assert target.read_bytes() == original


def test_cp1252_file_reads_as_text_and_binary_stays_binary(tmp_path: Path) -> None:
    text = tmp_path / "ansi.txt"
    text.write_bytes(f"{SWEDISH}\nrad2\n".encode("cp1252"))
    result = os_env._read_impl(text, 1, None)
    assert (result["encoding"], result["content"]) == ("utf-8", f"{SWEDISH}\nrad2\n")
    assert os_env._read_impl(text, 1, None, max_bytes=5)["truncated"] is True
    binary = tmp_path / "blob.bin"
    binary.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    assert os_env._read_impl(binary, 1, None)["encoding"] == "base64"


# Longer than the prefix that is sniffed to tell text from binary.
ASCII_START = "x = 1\r\n" * 1300


@pytest.mark.skipif(sys.platform != "win32", reason="Windows reads legacy code-page files")
@pytest.mark.parametrize(
    ("codec", "text"),
    [
        pytest.param("cp1252", f"{ASCII_START}{SWEDISH} foo\r\n", id="cp1252-after-ascii"),
        pytest.param("cp850", "Åsa Öberg foo\r\n", id="cp850"),
        pytest.param("cp850", f"{ASCII_START}Åsa foo\r\n", id="cp850-after-ascii"),
    ],
)
def test_ansi_and_oem_files_are_text_and_keep_their_bytes(
    tmp_path: Path, codec: str, text: str
) -> None:
    target = tmp_path / "legacy.txt"
    raw = text.encode(codec)
    target.write_bytes(raw)
    # The agent tool reads uncapped; the file service caps and keeps line ends.
    assert os_env._read_impl(target, 1, None)["content"] == text.replace("\r\n", "\n")
    assert os_env._read_impl(target, 1, None, max_bytes=1_000_000)["content"] == text
    viewed = workspace_fs._cap_file_bytes("legacy.txt", raw)
    assert (viewed.is_text, viewed.data) == (True, text.encode())
    assert os_env._edit_impl(target, "foo", "bar", None)["replacements"] == 1
    assert target.read_bytes() == raw.replace(b"foo", b"bar")
    os_env._write_impl(target, text)
    assert target.read_bytes() == raw


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01", id="png"),
        pytest.param(b"PK\x03\x04\x14\x00\x00\x00\x08\x00", id="zip"),
        pytest.param(b"MZ\x90\x00\x03\x00\x00\x00\x04\x00", id="exe"),
        pytest.param(b"MZP\x00\x02\x00\x00\x00\x04\x00", id="exe-ascii-only"),
        pytest.param(SWEDISH.encode("utf-16"), id="utf-16"),
        pytest.param("id,name\r\n".encode("utf-16-le"), id="utf-16-without-bom"),
        pytest.param(ASCII_START.encode() + b"PK\x03\x04\x14\x00", id="zip-after-ascii"),
    ],
)
def test_binary_files_are_never_shown_as_text(tmp_path: Path, raw: bytes) -> None:
    target = tmp_path / "blob.bin"
    target.write_bytes(raw)
    assert os_env._read_impl(target, 1, None)["encoding"] == "base64"
    assert os_env._read_impl(target, 1, None, max_bytes=1_000_000)["encoding"] == "base64"
    assert not workspace_fs._cap_file_bytes("blob.bin", raw).is_text


def test_binary_tail_after_an_ascii_start_keeps_the_byte_cap(tmp_path: Path) -> None:
    target = tmp_path / "late.bin"
    raw = b"a" * 8192 + b"\x00" + b"b" * 128
    target.write_bytes(raw)
    result = os_env._read_impl(target, 1, None, max_bytes=8192 + 64)
    assert (result["encoding"], result["truncated"]) == ("base64", True)
    assert result["returned_bytes"] == 8192 + 64


def test_utf8_bom_is_not_part_of_read_content(tmp_path: Path) -> None:
    target = tmp_path / "bom.txt"
    target.write_bytes(b"\xef\xbb\xbf" + SWEDISH.encode())
    assert os_env._read_impl(target, 1, None)["content"] == SWEDISH


def test_text_mode_run_decodes_oem_output_and_applies_universal_newlines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(windows_text, "console_oem_codec", lambda: "cp850")

    def fake(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert kwargs["text"] is False
        return subprocess.CompletedProcess([], 0, b"R\x84ksm\x94rg\x86s\r\n", b"")

    assert wrap_run_isolated(fake)(["x"], text=True).stdout == "Räksmörgås\n"


@pytest.mark.skipif(sys.platform != "win32", reason="uses cmd.exe and the console OEM code page")
def test_helper_shell_decodes_oem_file_names(tmp_path: Path) -> None:
    (tmp_path / "Räksmörgås.txt").write_text("x")
    (tmp_path / "Åsa.txt").write_text("x")
    helper = _helper_env(tmp_path.resolve(), "none")
    try:
        result = asyncio.run(helper.shell("dir /b"))
    finally:
        helper.close()
    assert result.get("exit_code") == 0, result
    assert "Räksmörgås.txt" in result["stdout"]
    assert "Åsa.txt" in result["stdout"]
    assert REPLACEMENT not in result["stdout"]


@pytest.mark.skipif(sys.platform != "win32", reason="runs the helper process on Windows")
def test_helper_file_tools_roundtrip_cp1252(tmp_path: Path) -> None:
    target = tmp_path / "ansi.txt"
    target.write_bytes(f"{SWEDISH}\nfoo\n".encode("cp1252"))
    helper = _helper_env(tmp_path.resolve(), "none")
    try:
        edited = asyncio.run(helper.edit("ansi.txt", old_text="foo", new_text="bar"))
        read = asyncio.run(helper.read("ansi.txt"))
    finally:
        helper.close()
    assert edited.get("replacements") == 1, edited
    assert read["content"] == f"{SWEDISH}\nbar\n"
    assert target.read_bytes() == f"{SWEDISH}\nbar\n".encode("cp1252")


@pytest.mark.skipif(sys.platform != "win32", reason="CREATE_NO_WINDOW is a Windows flag")
def test_run_isolated_children_get_a_hidden_console(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.inner import _proc

    seen: list[int] = []
    real_popen = subprocess.Popen

    def recording_popen(*args: object, **kwargs: object) -> subprocess.Popen[bytes]:
        seen.append(int(kwargs.get("creationflags", 0)))  # type: ignore[call-overload]
        return real_popen(*args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(_proc.subprocess, "Popen", recording_popen)
    _proc.run_isolated([sys.executable, "-c", "pass"], capture_output=True, timeout=30)
    assert seen and seen[0] & subprocess.CREATE_NO_WINDOW
    assert seen[0] & subprocess.CREATE_NEW_PROCESS_GROUP
    # Other spawns that use spawn_kwargs keep the caller's console.
    assert not _proc.spawn_kwargs()["creationflags"] & subprocess.CREATE_NO_WINDOW


@pytest.mark.skipif(sys.platform != "win32", reason="CREATE_NO_WINDOW is a Windows flag")
def test_wrap_no_window_gives_spawned_runner_a_hidden_console() -> None:
    from omnigent.inner import _proc, windows_os_text

    wrapped = windows_os_text.wrap_no_window(lambda: _proc.spawn_kwargs()["creationflags"])
    flags = wrapped()
    assert flags & subprocess.CREATE_NO_WINDOW
    assert flags & subprocess.CREATE_NEW_PROCESS_GROUP
    assert not _proc.spawn_kwargs()["creationflags"] & subprocess.CREATE_NO_WINDOW


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe is found by its Windows path")
@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["C:\Windows\cmd.exe", "/c", 'echo "a b"'], '"C:\Windows\cmd.exe" /d /s /c "echo "a b""'),
        (["cmd", "/C", "dir"], '"cmd" /d /s /c "dir"'),
        (["pwsh", "-Command", 'echo "a"'], ["pwsh", "-Command", 'echo "a"']),
        (["cmd.exe", "/c", "a", "b"], ["cmd.exe", "/c", "a", "b"]),
        ('"cmd.exe" /c dir', '"cmd.exe" /c dir'),
    ],
)
def test_cmd_argv_becomes_a_verbatim_command_line(
    monkeypatch: pytest.MonkeyPatch, argv: object, expected: object
) -> None:
    from omnigent.inner import windows_os_text

    monkeypatch.setattr(windows_os_text, "IS_WINDOWS", True)
    assert windows_os_text.cmd_command_line(argv) == expected
    monkeypatch.setattr(windows_os_text, "IS_WINDOWS", False)
    assert windows_os_text.cmd_command_line(argv) == argv


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe quoting is Windows-only")
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ('echo "hi there"', '"hi there"'),
        (f'"{sys.executable}" -c "print(6 * 7)"', "42"),
        ("echo a & echo b", "a \nb"),
    ],
)
def test_shell_tool_passes_quoted_commands_to_cmd_unchanged(
    tmp_path: Path, command: str, expected: str
) -> None:
    import os

    result = os_env._shell_impl(
        command=command,
        timeout=30,
        shell_path=os.environ.get("COMSPEC", "cmd.exe"),
        cwd=tmp_path,
    )
    assert result["exit_code"] == 0, result
    assert result["stdout"].strip() == expected


def test_invalid_bytes_after_a_utf8_prefix_still_read_as_binary(tmp_path: Path) -> None:
    target = tmp_path / "mixed.bin"
    target.write_bytes("Räksmörgås\n".encode() + b"a" * 9000 + b"\x81\x8d\x8f\x90\x9d")
    assert os_env._read_impl(target, 1, None)["encoding"] == "base64"
