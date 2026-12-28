"""A shell's forwarded variables reach its session's runner on Windows, and no other account."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import click
import pytest

from omnigent.harnesses.claude_native.windows_diagnostics import open_directory
from omnigent.host.session_env import (
    SESSION_ENV_PASSTHROUGH_ENV_VAR,
    consume_session_env_handoff,
    requested_session_env,
    session_env_handoff,
)

pytestmark = pytest.mark.windows_only
_VALUES = {"TOOL_TOKEN": "fixture-value"}


@pytest.fixture(autouse=True)
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OMNIGENT_DATA_DIR", str(tmp_path))
    return tmp_path / "session-env"


def test_listed_values_are_collected_and_wrong_names_refused() -> None:
    listed = {SESSION_ENV_PASSTHROUGH_ENV_VAR: " TOOL_TOKEN, UNSET ,"}
    assert requested_session_env({**listed, **_VALUES, "OTHER": "x"}) == _VALUES
    assert requested_session_env(_VALUES) == {}
    with pytest.raises(click.ClickException, match="cannot be forwarded"):
        requested_session_env({SESSION_ENV_PASSTHROUGH_ENV_VAR: "RUNNER_SERVER_URL"})


@pytest.mark.parametrize("exists", [True, False], ids=["open-folder", "no-folder"])
def test_values_are_handed_over_once_through_a_private_folder(folder: Path, exists: bool) -> None:
    if exists:
        folder.mkdir()  # it takes the rights of its parent
    with session_env_handoff("conv_a", _VALUES) as handoff_id:
        open_directory(folder)  # raises unless only this user has rights
        assert consume_session_env_handoff("conv_b", handoff_id) == {}
        assert consume_session_env_handoff("conv_a", handoff_id) == _VALUES
        assert consume_session_env_handoff("conv_a", handoff_id) == {}
    assert list(folder.iterdir()) == []


def test_an_id_that_looks_like_a_path_reads_nothing(folder: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_VALUES), encoding="utf-8")
    assert consume_session_env_handoff("conv_a", "no-folder-yet") == {}
    with session_env_handoff("conv_a", _VALUES):
        for handoff_id in ("..\\outside", str(outside)):
            assert consume_session_env_handoff("conv_a", handoff_id) == {}
    assert outside.exists()


def test_an_open_folder_or_an_old_file_is_not_read(
    folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with session_env_handoff("conv_a", _VALUES) as handoff_id:
        (path,) = folder.iterdir()
        text = path.read_text()
        old = time.time() - 3600
        os.utime(path, (old, old))
        assert consume_session_env_handoff("conv_a", handoff_id) == {}
        assert not path.exists()
        folder.rmdir()
        folder.mkdir()
        path.write_text(text)
        assert consume_session_env_handoff("conv_a", handoff_id) == {}
    assert "accessible by other users" in caplog.text
    assert _VALUES["TOOL_TOKEN"] not in caplog.text


def test_a_junction_in_place_of_the_folder_is_refused(folder: Path, tmp_path: Path) -> None:
    import _winapi

    target = tmp_path / "elsewhere"
    target.mkdir()
    _winapi.CreateJunction(str(target), str(folder))
    with pytest.raises(click.ClickException, match="accessible by other users"):
        with session_env_handoff("conv_a", _VALUES):
            pass
    assert list(target.iterdir()) == []
