"""Local agent-config bundling and listing on Windows, where ``dir_fd`` is missing.

Upstream walks the agent-controlled source with ``dir_fd`` and ``O_NOFOLLOW`` and
refuses platforms without them, so on Windows ``sys_session_create`` with
``config_path`` always failed and the local config listing was empty. This leaf
keeps the guarantee that no link or junction is followed. Each file is opened
first: Windows then refuses to rename any directory above it until the handle
closes, so the checks that follow are stable. Every component from the root down
must be a plain directory, and the opened file must be the one at that path.
"""

from __future__ import annotations

import io
import os
import stat
import tarfile
from collections.abc import Iterable
from pathlib import Path

from omnigent.windows_reparse import is_link_or_reparse

_JsonObject = dict[str, object]


def _require_directories(directories: Iterable[Path]) -> None:
    """Raise ``OSError`` unless every path is a plain directory (no link or junction)."""
    for directory in directories:
        if is_link_or_reparse(directory) or not stat.S_ISDIR(os.lstat(directory).st_mode):
            raise OSError(f"agent config path component is not a plain directory: {directory}")


def _read_file(root: Path, parts: tuple[str, ...]) -> tuple[bytes, os.stat_result]:
    """Read the regular file at ``root/parts`` without following a link anywhere below root.

    :param root: Trusted starting directory, e.g. the resolved os_env cwd.
    :param parts: Components from *root* to the file, e.g. ``("bundle", "helper.yaml")``.
    :returns: The file bytes and the ``fstat`` of the opened handle.
    :raises OSError: When a component is a link, junction or non-directory, or the
        file is not the plain regular file that was opened.
    """
    path = root.joinpath(*parts)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as handle:
        opened = os.fstat(handle.fileno())
        _require_directories(root.joinpath(*parts[:depth]) for depth in range(len(parts)))
        checked = os.lstat(path)
        if (
            not stat.S_ISREG(opened.st_mode)
            or is_link_or_reparse(path)
            or (checked.st_dev, checked.st_ino) != (opened.st_dev, opened.st_ino)
        ):
            raise OSError(f"agent config contains an unsupported file type: {parts[-1]}")
        return handle.read(), opened


def _add_entry(tf: tarfile.TarFile, root: Path, parts: tuple[str, ...], arcname: str) -> None:
    """Add ``root/parts`` to *tf*, packing links as link members and recursing into directories."""
    path = root.joinpath(*parts)
    entry = os.lstat(path)
    if is_link_or_reparse(path):
        link = tarfile.TarInfo(arcname)
        link.type = tarfile.SYMTYPE
        link.linkname = os.readlink(path)
        tf.addfile(link)
        return
    if stat.S_ISDIR(entry.st_mode):
        for child in sorted(os.listdir(path)):
            _add_entry(tf, root, (*parts, child), f"{arcname}/{child}" if arcname else child)
        return
    if not stat.S_ISREG(entry.st_mode):
        raise OSError(f"agent config contains an unsupported file type: {arcname}")
    content, opened = _read_file(root, parts)
    member = tarfile.TarInfo(arcname)
    member.size = len(content)
    member.mtime = int(opened.st_mtime)
    member.mode = stat.S_IMODE(opened.st_mode)
    tf.addfile(member, io.BytesIO(content))


def bundle_local_agent_source(root: Path, source: Path) -> bytes:
    """Build gzipped agent-bundle bytes from *source* under *root* (Windows form).

    Same contract as upstream ``tool_dispatch._bundle_local_agent_source``: a YAML
    file or directory is tarred, any other file passes through as raw bytes, and
    nested links are packed as link members for the server to refuse.

    :param root: Resolved os_env cwd containing *source*.
    :param source: Resolved agent YAML, agent directory or bundle file under *root*.
    :raises OSError: When a component is missing, a link or junction, or not a
        directory, or the source contains a special file.
    """
    parts = source.relative_to(root).parts
    _require_directories(root.joinpath(*parts[:depth]) for depth in range(max(len(parts), 1)))
    entry = os.lstat(source)
    plain = not is_link_or_reparse(source)
    if plain and stat.S_ISREG(entry.st_mode) and source.suffix.lower() not in {".yaml", ".yml"}:
        return _read_file(root, parts)[0]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        _add_entry(tf, root, parts, "" if plain and stat.S_ISDIR(entry.st_mode) else source.name)
    return buf.getvalue()


def scan_local_agent_configs(configs_dir: Path) -> list[_JsonObject]:
    """List ``name``/``path``/``description`` of the YAML configs in *configs_dir* (Windows form).

    Same contract as upstream ``tool_dispatch._scan_local_agent_configs``: both
    *configs_dir* and its parent must be plain directories, links and invalid or
    non-mapping YAML are skipped, and an unscannable directory yields ``[]``.

    :param configs_dir: e.g. ``<cwd>/.omnigent/agent-configs``.
    """
    import yaml

    root = configs_dir.parent
    try:
        _require_directories((root, configs_dir))
        names = sorted(os.listdir(configs_dir))
    except OSError:
        return []
    entries: list[_JsonObject] = []
    for name in names:
        if not name.endswith(".yaml"):
            continue
        try:
            content, _ = _read_file(root, (configs_dir.name, name))
            loaded = yaml.safe_load(content.decode("utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if not isinstance(loaded, dict):
            continue
        entries.append(
            {
                "name": loaded.get("name"),
                "path": str(configs_dir / name),
                "description": loaded.get("description"),
            }
        )
    return entries
