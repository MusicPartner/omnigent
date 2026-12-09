"""Local agent-config bundling and listing on Windows, without ``dir_fd``."""

from __future__ import annotations

import io
import os
import sys
import tarfile
from pathlib import Path

import pytest

from omnigent.errors import OmnigentError
from omnigent.runner import tool_dispatch, windows_agent_bundle
from omnigent.server.bundles import validate_agent_bundle
from tests._helpers.session import bundle_files

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions")

_CONFIG = b"name: helper\nprompt: do helpful things\nexecutor:\n  harness: claude-sdk\n"


def _junction(target: Path, link: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


@pytest.mark.parametrize("source_kind", ["yaml", "directory", "archive"])
def test_bundle_keeps_supported_sources(tmp_path: Path, source_kind: str) -> None:
    """The patched upstream entry point bundles each source shape on Windows."""
    source = tmp_path / "helper.yaml"
    if source_kind == "directory":
        source = tmp_path / "bundle"
        (source / "nested").mkdir(parents=True)
        (source / "helper.yaml").write_bytes(_CONFIG)
        (source / "nested" / "notes.txt").write_text("reference notes")
    elif source_kind == "archive":
        source = tmp_path / "bundle.tar.gz"
        source.write_bytes(bundle_files({"helper.yaml": _CONFIG}))
    else:
        source.write_bytes(_CONFIG)

    payload = tool_dispatch._bundle_local_agent_source(tmp_path, source)

    assert validate_agent_bundle(payload).name == "helper"
    if source_kind == "archive":
        assert payload == source.read_bytes()
        return
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        member = archive.extractfile("helper.yaml")
        assert member is not None
        assert member.read() == _CONFIG
        if source_kind == "directory":
            notes = archive.extractfile("nested/notes.txt")
            assert notes is not None
            assert notes.read() == b"reference notes"


def test_bundle_refuses_a_junction_above_the_source(tmp_path: Path) -> None:
    """A junction between the root and the source is never followed."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "helper.yaml").write_bytes(_CONFIG)
    root = tmp_path / "root"
    root.mkdir()
    _junction(outside, root / "configs")

    with pytest.raises(OSError, match="not a plain directory"):
        tool_dispatch._bundle_local_agent_source(root, root / "configs" / "helper.yaml")


def test_bundle_packs_a_nested_junction_as_a_link_member(tmp_path: Path) -> None:
    """A junction inside a source directory becomes a link the server refuses."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("not for the bundle")
    source = tmp_path / "bundle"
    source.mkdir()
    (source / "helper.yaml").write_bytes(_CONFIG)
    _junction(outside, source / "linked")

    payload = tool_dispatch._bundle_local_agent_source(tmp_path, source)

    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        assert archive.getmember("linked").issym()
        assert "linked/secret.txt" not in archive.getnames()
    with pytest.raises(OmnigentError, match="link"):
        validate_agent_bundle(payload)


def test_read_refuses_a_file_opened_through_a_junction(tmp_path: Path) -> None:
    """The component check after the open sees the junction the open went through."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "helper.yaml").write_bytes(_CONFIG)
    _junction(outside, tmp_path / "linked")

    with pytest.raises(OSError, match="not a plain directory"):
        windows_agent_bundle._read_file(tmp_path, ("linked", "helper.yaml"))


def test_an_open_file_pins_the_directories_above_it(tmp_path: Path) -> None:
    """Windows refuses to rename a directory above an open file; the checks rely on it."""
    nested = tmp_path / "outer" / "inner"
    nested.mkdir(parents=True)
    (nested / "helper.yaml").write_bytes(_CONFIG)
    fd = os.open(nested / "helper.yaml", os.O_RDONLY)
    try:
        for directory in (tmp_path / "outer", nested):
            with pytest.raises(PermissionError):
                directory.rename(directory.with_name(directory.name + "-moved"))
    finally:
        os.close(fd)


def test_scan_keeps_regular_yaml_metadata(tmp_path: Path) -> None:
    """Listing skips invalid, non-mapping and directory entries on Windows."""
    configs = tmp_path / ".omnigent" / "agent-configs"
    configs.mkdir(parents=True)
    config = configs / "helper.yaml"
    config.write_text("name: helper\ndescription: Reference helper\n")
    (configs / "invalid.yaml").write_text("name: [")
    (configs / "directory.yaml").mkdir()
    (configs / "list.yaml").write_text("- item\n")
    (configs / "notes.txt").write_text("name: ignored\n")

    assert tool_dispatch._scan_local_agent_configs(configs) == [
        {"name": "helper", "path": str(config), "description": "Reference helper"}
    ]


@pytest.mark.parametrize("component", [".omnigent", "agent-configs"])
def test_scan_refuses_a_junctioned_directory(tmp_path: Path, component: str) -> None:
    """Both writable components of the config directory must be plain directories."""
    target = tmp_path / "elsewhere"
    target_configs = target / "agent-configs" if component == ".omnigent" else target
    target_configs.mkdir(parents=True)
    (target_configs / "helper.yaml").write_text("name: helper\n")
    config_root = tmp_path / ".omnigent"
    if component == ".omnigent":
        _junction(target, config_root)
    else:
        config_root.mkdir()
        _junction(target, config_root / component)

    assert tool_dispatch._scan_local_agent_configs(config_root / "agent-configs") == []
