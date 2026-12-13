"""Windows variant of the Claude SDK home-settings test, which sets HOME only."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("settings_text", "expected", "has_api_key_helper"),
    [
        (
            '{"env": {"ANTHROPIC_BEDROCK_BASE_URL": "https://gateway.example", "RETRIES": 3}}',
            {"ANTHROPIC_BEDROCK_BASE_URL": "https://gateway.example"},
            False,
        ),
        ('{"apiKeyHelper": "printf %s helper-token"}', {}, True),
        ("{not json", {}, False),
        ('{"env": ["ANTHROPIC_BEDROCK_BASE_URL"]}', {}, False),
        (None, {}, False),
    ],
    ids=[
        "string-entries",
        "helper-without-env",
        "malformed-json",
        "env-not-object",
        "missing-file",
    ],
)
def test_claude_user_settings_env_reads_home_settings(
    settings_text: str | None,
    expected: dict[str, str],
    has_api_key_helper: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnigent.inner.claude_sdk_executor import (
        _claude_user_settings_env,
        _claude_user_settings_env_with_sources,
    )

    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    # pathlib.Path.home() uses USERPROFILE on Windows and HOME on POSIX.
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    if settings_text is not None:
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "settings.json").write_text(settings_text)

    assert _claude_user_settings_env() == expected
    assert _claude_user_settings_env_with_sources()[2] is has_api_key_helper
