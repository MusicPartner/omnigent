"""Native attachment cache on Windows: private root, handle-pinned files, resize aliases.

Upstream places attachments with ``dir_fd`` and ``O_NOFOLLOW``, which Windows lacks.
Each wrapper passes through off Windows and otherwise hands the upstream function's
own inputs to ``omnigent.inner.windows_attachments``.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register

_ATTACHMENTS = "omnigent.inner.native_attachments"


def _cache_dir(original: Callable[[Path], Path], module: Any) -> Callable[[Path], Path]:
    @functools.wraps(original)
    def attachment_cache_dir(bridge_dir: Path) -> Path:
        upstream = original(bridge_dir)
        if os.name != "nt":
            return upstream
        from omnigent.inner.windows_attachments import default_cache_root
        from omnigent.process_logging import DATA_DIR_ENV_VAR

        # An explicit data dir wins; the default root is %LOCALAPPDATA%\OmnigentPrivate.
        explicit = os.environ.get(DATA_DIR_ENV_VAR)
        root = (module.data_dir() if explicit else default_cache_root()).absolute()
        return root / "attachments" / upstream.name

    return attachment_cache_dir


def _materialize(
    original: Callable[[Mapping[str, object], Path], Path | None], module: Any
) -> Callable[[Mapping[str, object], Path], Path | None]:
    @functools.wraps(original)
    def materialize_attachment(block: Mapping[str, object], bridge_dir: Path) -> Path | None:
        if os.name != "nt":
            return original(block, bridge_dir)
        from omnigent.inner import windows_attachments

        # Same decode and name refusal as upstream, then the Windows placement.
        decoded = module._decode_attachment_block(block)
        if decoded is None:
            return None
        raw_bytes, filename = decoded
        if filename in (".", "..") or os.sep in filename:
            return None
        attachments_dir = module.attachment_cache_dir(bridge_dir)
        try:
            return windows_attachments.materialize_attachment(attachments_dir, filename, raw_bytes)
        except (OSError, ValueError) as exc:
            module._logger.warning("Refusing Windows attachment %r: %s", filename, exc)
            return None

    return materialize_attachment


def _resize_metadata_path(
    original: Callable[[Path, object], Path], module: Any
) -> Callable[[Path, object], Path]:
    @functools.wraps(original)
    def codex_resize_metadata_path(path: Path, source_metadata: object) -> Path:
        if os.name != "nt":
            return original(path, source_metadata)
        from omnigent.inner import windows_attachments

        dimensions = module.resize_dimensions(source_metadata)
        if dimensions is None:
            return path
        try:
            return windows_attachments.resize_metadata_path(
                path, width=dimensions["width"], height=dimensions["height"]
            )
        except (OSError, ValueError) as exc:
            module._logger.warning("Failed to add resize metadata to Codex image path: %s", exc)
            return path

    return codex_resize_metadata_path


register(
    Patch(
        _ATTACHMENTS,
        "attachment_cache_dir",
        _cache_dir,
        "ff48c30735b3f364",
        "keep attachments under the private per-user root unless a data dir is set",
    )
)
register(
    Patch(
        _ATTACHMENTS,
        "materialize_attachment",
        _materialize,
        "075c71a03b7aac33",
        "place attachments through non-reparse handles (no dir_fd or O_NOFOLLOW)",
    )
)
register(
    Patch(
        _ATTACHMENTS,
        "codex_resize_metadata_path",
        _resize_metadata_path,
        "0b76cf5e7d45bfba",
        "create the resize alias through the handle-pinned attachment cache",
    )
)
