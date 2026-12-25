"""Windows launch and statusLine chaining helpers for the Claude native wrapper."""

from __future__ import annotations

import argparse
import base64
import subprocess

import pytest

from omnigent.harnesses.claude_native import windows_status


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chain", default=None)
    return parser


def test_status_parse_args_decodes_chain_b64() -> None:
    encoded = base64.b64encode(b"echo hi").decode("ascii")
    args = windows_status.parse_args(_parser(), ["--chain-b64", encoded])
    assert args.chain == "echo hi"


def test_status_parse_args_rejects_bad_chain_b64(capsys: pytest.CaptureFixture[str]) -> None:
    args = windows_status.parse_args(_parser(), ["--chain", "x", "--chain-b64", "!!"])
    assert args.chain is None
    assert "invalid encoded chain" in capsys.readouterr().err


def test_status_run_chain_posix_passes_arguments_through(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def fake_run(*args: object, **kwargs: object) -> None:
        calls.append((args, kwargs))

    monkeypatch.setattr(windows_status.os, "name", "posix")
    monkeypatch.setattr(subprocess, "run", fake_run)
    windows_status.run_chain("echo hi", shell=True, text=True)
    assert calls == [(("echo hi",), {"shell": True, "text": True})]


def test_status_run_chain_windows_uses_git_bash_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.harnesses.claude_native import windows_hooks

    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def fake_run(*args: object, **kwargs: object) -> None:
        calls.append((args, kwargs))

    monkeypatch.setattr(windows_status.os, "name", "nt")
    monkeypatch.setattr(windows_hooks, "status_shell_command", lambda c: ["bash", "-c", c])
    monkeypatch.setattr(subprocess, "run", fake_run)
    windows_status.run_chain("echo hi", shell=True, text=True)
    assert calls == [
        (
            (["bash", "-c", "echo hi"],),
            {"shell": False, "text": True, "encoding": "utf-8", "errors": "replace"},
        )
    ]
