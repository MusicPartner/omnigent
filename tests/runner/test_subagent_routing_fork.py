"""Windows routing advertisement: written owner-only, so Smart Routing keeps its router."""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest

from omnigent.runner import subagent_routing
from omnigent.runner.subagent_routing import SessionRoutingClass, ensure_session_router_quietly

pytestmark = pytest.mark.windows_only


def test_advertisement_has_owner_only_acl_and_leaves_no_temp(tmp_path: Path) -> None:
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl

    path = subagent_routing.write_advertisement(
        tmp_path, url="http://127.0.0.1:1", token="tok", session_id="conv_x"
    )
    subagent_routing.write_advertisement(tmp_path, url="http://127.0.0.1:2", token="tok2")

    _WindowsOwnerAcl().verify(path, directory=False)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert (payload["url"], payload["token"], payload["pid"]) == (
        "http://127.0.0.1:2",
        "tok2",
        os.getpid(),
    )
    assert "session_id" not in payload
    assert [p.name for p in tmp_path.iterdir()] == [path.name]


def test_advertisement_replaces_a_planted_link_instead_of_writing_through_it(
    tmp_path: Path,
) -> None:
    """A hard link planted at the advertisement name must not receive the token."""
    bridge = tmp_path / "bridge"
    bridge.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("unchanged", encoding="utf-8")
    os.link(outside, bridge / subagent_routing.ADVERTISEMENT_FILE)

    path = subagent_routing.write_advertisement(bridge, url="http://127.0.0.1:1", token="secret")

    assert outside.read_text(encoding="utf-8") == "unchanged"
    assert json.loads(path.read_text(encoding="utf-8"))["token"] == "secret"


def test_advertisement_replaces_a_planted_symlink_and_leaves_its_target_alone(
    tmp_path: Path,
) -> None:
    """A symlink planted at the advertisement name must not lead the token elsewhere."""
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl

    outside = tmp_path / "outside.json"
    outside.write_text("not yours", encoding="utf-8")
    bridge = tmp_path / "bridge"
    bridge.mkdir()
    try:
        os.symlink(outside, bridge / subagent_routing.ADVERTISEMENT_FILE)
    except OSError as exc:
        pytest.skip(f"symlink privilege missing: {exc}")

    path = subagent_routing.write_advertisement(bridge, url="http://127.0.0.1:1", token="tok")

    assert not path.is_symlink()
    _WindowsOwnerAcl().verify(path, directory=False)
    assert outside.read_text(encoding="utf-8") == "not yours"


def test_the_turn_router_writes_through_the_owner_only_writer(tmp_path: Path) -> None:
    """turn_routing bound the name at import; its advertisements must be owner-only too."""
    from omnigent.inner.claude_sdk_key_file import _WindowsOwnerAcl
    from omnigent.runner import turn_routing

    path = turn_routing.write_advertisement(
        tmp_path, url="http://127.0.0.1:1", token="tok", filename="turn_router.json"
    )

    assert path.name == "turn_router.json"
    _WindowsOwnerAcl().verify(path, directory=False)


@pytest.mark.asyncio
async def test_a_smart_routing_session_gets_its_router(tmp_path: Path) -> None:
    async with httpx.AsyncClient(base_url="http://server.invalid") as server_client:
        router = ensure_session_router_quietly(
            "conv_windows_route",
            bridge_dir=tmp_path,
            server_client=server_client,
            harness="claude-sdk",
            routing_class=SessionRoutingClass(routing_enabled=True, auto_harness=False),
        )
    assert router is not None
    try:
        advertised = json.loads(
            (tmp_path / subagent_routing.ADVERTISEMENT_FILE).read_text(encoding="utf-8")
        )
        assert advertised["url"] == router.url
        assert advertised["session_id"] == "conv_windows_route"
    finally:
        router.close()
