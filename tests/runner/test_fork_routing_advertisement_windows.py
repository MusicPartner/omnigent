"""The routing endpoint advertisement carries a bearer token: owner-only on Windows."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from omnigent.inner.hook_scripts.subagent_router import read_router_endpoint
from omnigent.runner import turn_routing
from omnigent.runner.subagent_routing import (
    ADVERTISEMENT_FILE,
    write_advertisement,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows owner-only DACL")


def _owner_acl():  # the Windows-only helper class
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl

    return _WindowsOwnerAcl()


def test_the_advertisement_is_written_owner_only_and_reads_back(tmp_path: Path) -> None:
    path = write_advertisement(
        tmp_path, url="http://127.0.0.1:1234", token="tok", session_id="conv_1"
    )
    assert path == tmp_path / ADVERTISEMENT_FILE
    _owner_acl().verify(path, directory=False)
    endpoint = read_router_endpoint(tmp_path)
    assert endpoint is not None
    assert (endpoint.url, endpoint.token) == ("http://127.0.0.1:1234", "tok")
    assert [entry.name for entry in tmp_path.iterdir()] == [ADVERTISEMENT_FILE]


def test_the_turn_router_shares_the_owner_only_writer(tmp_path: Path) -> None:
    # turn_routing imported the name at import; it must be the wrapped writer too.
    path = turn_routing.write_advertisement(
        tmp_path, url="http://127.0.0.1:1", token="tok", filename="turn_router.json"
    )
    assert path.name == "turn_router.json"
    _owner_acl().verify(path, directory=False)


def test_a_planted_link_at_the_name_is_replaced_and_its_target_left_alone(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text("not yours", encoding="utf-8")
    bridge = tmp_path / "bridge"
    bridge.mkdir()
    try:
        os.symlink(outside, bridge / ADVERTISEMENT_FILE)
    except OSError as exc:
        pytest.skip(f"symlink privilege missing: {exc}")

    path = write_advertisement(bridge, url="http://127.0.0.1:1", token="tok")

    assert not path.is_symlink()
    _owner_acl().verify(path, directory=False)
    assert outside.read_text(encoding="utf-8") == "not yours"
