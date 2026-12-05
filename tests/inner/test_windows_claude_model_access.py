"""Claude model access reads the OAuth credential file where ``O_NOFOLLOW`` is missing."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent._fork import patches
from omnigent.inner import claude_model_access, windows_claude_model_access

patches.install()


def _write_credentials(config_dir: Path) -> Path:
    expires = int((time.time() + 3600) * 1000)
    payload = {"claudeAiOauth": {"accessToken": "token-from-file", "expiresAt": expires}}
    path = config_dir / ".credentials.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _access(config_dir: Path) -> claude_model_access.ClaudeModelAccess:
    env = {"CLAUDE_CONFIG_DIR": str(config_dir), "HOME": str(config_dir.parent)}
    return claude_model_access.resolve_claude_model_access(env, cwd=config_dir.parent)


def test_proxy_supplies_only_missing_flags() -> None:
    fake_os = SimpleNamespace(O_NONBLOCK=4, O_RDONLY=0)
    proxy = windows_claude_model_access.proxy_os(fake_os)  # type: ignore[arg-type]
    assert (proxy.O_NOFOLLOW, proxy.O_NONBLOCK, proxy.O_RDONLY) == (0, 4, 0)


def test_oauth_credential_file_is_read(tmp_path: Path) -> None:
    config_dir = tmp_path / ".claude"
    config_dir.mkdir()
    _write_credentials(config_dir)
    assert _access(config_dir).credential() == "token-from-file"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows guard for the proxied open")
def test_hard_linked_credential_file_is_still_refused(tmp_path: Path) -> None:
    config_dir = tmp_path / ".claude"
    config_dir.mkdir()
    source = _write_credentials(config_dir)
    os.link(source, tmp_path / "second-name.json")
    with pytest.raises(ValueError, match="hard links"):
        _access(config_dir).credential()
