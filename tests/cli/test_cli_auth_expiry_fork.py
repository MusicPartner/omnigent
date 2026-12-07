"""Fork-owned tests for the stored-login expiry log level."""

from __future__ import annotations

import logging
import time

import pytest

from omnigent import cli_auth

_SERVER = "http://server.example"


@pytest.fixture(autouse=True)
def _isolated_tokens(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_auth, "_token_file_path", lambda: tmp_path / "auth_tokens.json")
    monkeypatch.setattr(cli_auth, "_warned_expired_servers", set())


def _store_expired(refresh_token: str | None) -> None:
    cli_auth.store_token(
        server_url=_SERVER,
        token="jwt-lapsed",
        user_id="user",
        expires_at=time.time() - 10,
        refresh_token=refresh_token,
    )


def test_an_expired_session_that_can_refresh_is_only_a_debug_note(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _store_expired("refresh-grant")
    with caplog.at_level(logging.DEBUG, logger="omnigent.cli_auth"):
        assert cli_auth.load_token(_SERVER) is None
    (record,) = [r for r in caplog.records if "expired" in r.getMessage()]
    assert record.levelno == logging.DEBUG


def test_a_failed_refresh_still_warns(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    _store_expired("refresh-grant")

    def refused(*_args: object, **_kwargs: object) -> httpx.Response:
        raise httpx.ConnectError("unreachable")

    monkeypatch.setattr(httpx, "post", refused)
    with caplog.at_level(logging.DEBUG, logger="omnigent.cli_auth"):
        assert cli_auth.refresh_stored_token(_SERVER) is None
    assert any(
        r.levelno == logging.WARNING and "refresh" in r.getMessage().lower()
        for r in caplog.records
    )
