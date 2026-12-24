"""Fork-owned tests: caller ``--settings`` composition where POSIX-only forms are missing."""

from __future__ import annotations

import base64
import errno
import os
import shlex
from pathlib import Path

import pytest

import omnigent.cli  # noqa: F401  (installs the fork patches)
from omnigent.harnesses.claude_native import bridge, caller_settings, windows_caller_settings


def test_baseline_read_works_without_o_nofollow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    baseline = tmp_path / "settings.json"
    baseline.write_text('{"model": "x"}', encoding="utf-8")

    assert caller_settings._read_caller_settings(baseline, nofollow=True) == '{"model": "x"}'


def test_baseline_read_refuses_a_link_without_o_nofollow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "elsewhere.json"
    target.write_text("{}", encoding="utf-8")
    link = tmp_path / "settings.json"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this account cannot create symlinks")
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)

    with pytest.raises(OSError) as refused:
        caller_settings._read_caller_settings(link, nofollow=True)

    assert refused.value.errno == errno.ELOOP
    # A read that does not ask for the check still follows the link.
    assert caller_settings._read_caller_settings(link) == "{}"


@pytest.mark.parametrize("windows", [True, False])
def test_merged_caller_status_line_takes_the_platform_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    monkeypatch.setattr(windows_caller_settings, "IS_WINDOWS", windows)
    baseline = {
        "statusLine": {"type": "command", "command": bridge._status_line_command(tmp_path, None)}
    }
    caller = {"statusLine": {"type": "command", "command": "printf custom", "padding": 2}}

    merged = caller_settings._merge_caller_settings(baseline, [caller], tmp_path)

    status_line = merged["statusLine"]
    assert status_line["padding"] == 2
    if not windows:
        assert status_line["command"] == bridge._status_line_command(
            tmp_path, "printf custom", bridge._claude_config_edit_guard_enabled()
        )
        return
    tokens = shlex.split(status_line["command"])
    assert "omnigent.harnesses.claude_native.status" in tokens
    encoded = tokens[tokens.index("--chain-b64") + 1]
    assert base64.b64decode(encoded).decode("utf-8") == "printf custom"
