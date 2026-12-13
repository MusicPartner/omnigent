"""Links that work on Windows without Developer Mode.

Upstream links shared homes and skills with symlinks, which Windows only allows with Developer
Mode or the symlink privilege. These helpers keep a symlink when Windows allows one and
otherwise use what needs no privilege: a directory junction, or a hard link for a file.
"""

from __future__ import annotations

import functools
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from omnigent._platform import IS_WINDOWS

logger = logging.getLogger(__name__)


def is_link(path: Path) -> bool:
    """Whether *path* is a symlink or a directory junction."""
    return path.is_symlink() or path.is_junction()


def link_entry(link: Path, source: Path) -> bool:
    """Link *link* to *source* without symlink rights when needed; an existing *link* stays.

    :param link: Path to create, e.g. a session home's ``skills`` entry.
    :param source: Existing file or directory to share.
    :returns: Whether a link was created.
    """
    if link.exists() or is_link(link) or not source.exists():
        return False
    try:
        if source.is_dir():
            from omnigent.inner.codex_staging import link_codex_skills_dir

            link_codex_skills_dir(link, source.resolve())  # symlink, else a junction
        else:
            try:
                link.symlink_to(source)
            except OSError:
                os.link(source, link)  # Codex-style rename-on-save writers sever this
    except OSError as exc:
        logger.warning("Could not link %s -> %s without symlink rights: %s", link, source, exc)
        return False
    return True


def remove_link(link: Path) -> None:
    """Remove a symlink or junction without touching what it points to."""
    if link.is_junction():
        os.rmdir(link)
    elif link.is_symlink():
        link.unlink()


def links_to(link: Path, source: Path) -> bool:
    """Whether *link* currently resolves to *source*."""
    try:
        return link.exists() and source.exists() and os.path.samefile(link, source)
    except OSError:
        return False


def before(prepare: Callable[..., None]) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Wrap a function so *prepare* links entries first; upstream then keeps existing ones."""

    def wrap(original: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(original)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if IS_WINDOWS:
                prepare(*args, **kwargs)
            return original(*args, **kwargs)

        return wrapper

    return wrap


def link_codex_home_dirs(module: Any, target_dir: Path, source_dir: Path, **kwargs: Any) -> None:
    """Junction the shared Codex home directories (rules, memories, OAuth locks, plugin cache)."""
    minimal = kwargs.get("minimal_config")
    if minimal is None:
        minimal = module.codex_minimal_config_requested()
    if minimal:
        return
    for relative in module._CODEX_HOME_SYMLINK_DIRS:
        source = Path(source_dir) / relative
        if source.is_dir():
            (Path(target_dir) / relative).parent.mkdir(parents=True, exist_ok=True)
            link_entry(Path(target_dir) / relative, source)


def link_kimi_home(module: Any, session_home: Path, *_args: Any, **_kwargs: Any) -> None:
    """Share the user's Kimi home entries with a session home, as upstream's symlinks do."""
    user_home = module.resolve_user_kimi_home()
    if not user_home.is_dir():
        return
    Path(session_home).mkdir(parents=True, exist_ok=True)
    for entry in user_home.iterdir():
        if entry.name not in module._PRIVATE_ENTRIES:
            link_entry(Path(session_home) / entry.name, entry)


def link_pi_agent_resources(module: Any, managed_dir: Path, global_agent_dir: Path) -> None:
    """Share Pi agent resources; a junction left from a previous root is replaced."""
    for name in module._PI_AGENT_RESOURCES:
        source, target = Path(global_agent_dir) / name, Path(managed_dir) / name
        try:
            if target.is_junction() and not links_to(target, source):
                remove_link(target)
        except OSError as exc:
            logger.warning("Could not replace stale Pi resource link %s: %s", target, exc)
            continue
        link_entry(target, source)


def wrap_restore_user_link(original: Callable[..., None]) -> Callable[..., None]:
    """Link the user's Pi MCP file with a hard link when Windows refuses the symlink."""

    @functools.wraps(original)
    def restore(target: Path, source: Path, digest: Path) -> None:
        try:
            original(target, source, digest)
        except OSError:
            if not IS_WINDOWS or not link_entry(Path(target), Path(source)):
                raise

    return restore


def wrap_link_into_isolated_gemini_dir(original: Callable[..., None]) -> Callable[..., None]:
    """Junction a Gemini tree into the bridge dir when Windows refuses the symlink."""

    @functools.wraps(original)
    def link_tree(real: Path, link: Path) -> None:
        original(real, link)
        if IS_WINDOWS and Path(real).is_dir():
            link_entry(Path(link), Path(real).resolve())

    return link_tree


class _PrivilegeFreeLinkPath(Path):
    """A path whose links need no symlink rights; paths derived from it link the same way.

    Upstream code that receives one keeps its own decisions about what to link or drop:
    a refused directory symlink becomes a junction, and a junction counts as a link.
    """

    def symlink_to(self, target: Any, target_is_directory: bool = False) -> None:
        try:
            super().symlink_to(target, target_is_directory)
        except OSError:
            source = Path(target)
            if not source.is_dir():
                raise
            from omnigent.inner.codex_staging import link_codex_skills_dir

            link_codex_skills_dir(Path(self), source.resolve())

    def is_symlink(self) -> bool:
        return is_link(Path(self))

    def unlink(self, missing_ok: bool = False) -> None:
        if Path(self).is_junction():
            remove_link(Path(self))
        else:
            super().unlink(missing_ok)


def wrap_orchestrator_skills(original: Callable[..., None]) -> Callable[..., None]:
    """Let upstream link and drop framework skills as junctions; it still selects them."""

    @functools.wraps(original)
    def ensure(bundle_dir: Path, *args: Any, **kwargs: Any) -> None:
        if IS_WINDOWS:
            bundle_dir = _PrivilegeFreeLinkPath(bundle_dir)
        original(bundle_dir, *args, **kwargs)

    return ensure
