"""Windows hooks of the Claude SDK executor module."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from omnigent.inner import claude_sdk_executor as sdk


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_find_system_claude_prefers_native_only_on_win32(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    monkeypatch.setattr(sdk, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setattr(sdk, "resolve_cli_binary", Mock(return_value="claude.cmd"))
    prefer = Mock(return_value="claude.exe")
    monkeypatch.setattr(sdk, "prefer_native_claude_exe", prefer)
    assert sdk._find_system_claude() == ("claude.exe" if platform == "win32" else "claude.cmd")
