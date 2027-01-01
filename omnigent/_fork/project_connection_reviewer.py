"""On an inference-key connection, Codex's automatic reviewer uses a model the connection has.

"Approve for me" sends each request to a reviewer model. Codex asks for ``codex-auto-review`` when
a configured model catalog lists it, and a gateway that wants its own model ids refuses that name.
Without the entry, and without an entry that names another reviewer, Codex reviews with the
session's own model. Who decides, and that a failed review runs nothing, stays Codex's.
"""

from __future__ import annotations

import functools
import json
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from omnigent._fork.patches import Patch, register

_logger = logging.getLogger(__name__)

_CODEX_REVIEWER = "codex-auto-review"
_CATALOG_KEY = "model_catalog_json"
_CATALOG_FILE = "connection_model_catalog.json"


def without_codex_reviewer(catalog: dict[str, Any]) -> dict[str, Any] | None:
    """*catalog* with no reviewer of its own, or ``None`` when it needs no change."""
    models = [
        {**model, "auto_review_model_override": None}
        if model.get("auto_review_model_override")
        else model
        for model in catalog["models"]
        if model.get("slug") != _CODEX_REVIEWER
    ]
    # Codex refuses a catalog without a model.
    return {**catalog, "models": models} if models and models != catalog["models"] else None


def _configured_catalog(server: Any) -> Path | None:
    """The catalog file Codex reads for *server*: of the launch, the repository, then the home."""
    from omnigent.harnesses.codex_native.launch_args import absolute_codex_path
    from omnigent.mcp_disabled_servers import (
        CODEX_SYSTEM_CONFIG_PATH,
        _canonical_git_root,
        _codex_cli_overrides,
        _codex_layer_trusted,
        _read_codex_config,
    )

    home_file = server.codex_home / "config.toml"
    home = _read_codex_config(home_file, [])
    layers = [(_codex_cli_overrides(server.config_overrides, home_file), server.cwd)]
    folders = [server.cwd, *server.cwd.parents]
    root = next((i for i, folder in enumerate(folders) if (folder / ".git").exists()), 0)
    for folder in folders[: root + 1]:
        if _codex_layer_trusted(
            home.get("projects"), folder, folders[root], _canonical_git_root(server.cwd)
        ):
            file = folder / ".codex" / "config.toml"
            layers.append((_read_codex_config(file, []), file.parent))
    layers.append((home, home_file.parent))
    if os.name == "posix":
        system = _read_codex_config(CODEX_SYSTEM_CONFIG_PATH, [])
        layers.append((system, CODEX_SYSTEM_CONFIG_PATH.parent))
    for config, base in layers:
        if isinstance(named := config.get(_CATALOG_KEY), str):
            return Path(absolute_codex_path(named, base))
    return None


def _session_catalog(server: Any) -> Path | None:
    """Write the session's own copy of its catalog without Codex's reviewer, if it names one."""
    source = _configured_catalog(server)
    if source is None:
        return None  # Codex's built-in list never names the reviewer for another provider.
    target = server.codex_home / _CATALOG_FILE
    try:
        changed = without_codex_reviewer(json.loads(source.read_text(encoding="utf-8")))
        if changed is None:
            return None
        target.write_text(json.dumps(changed), encoding="utf-8")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        # The review then fails at the gateway, and a request without a review does not run.
        _logger.warning("could not prepare the reviewer's model: %s", type(error).__name__)
        return None
    return target


def _session_model_reviews(
    original: Callable[[Any, str | None], Awaitable[None]],
    _module: Any,
) -> Callable[[Any, str | None], Awaitable[None]]:
    @functools.wraps(original)
    async def _prepare_launch_model_catalog(self: Any, model: str | None) -> None:
        import asyncio

        await original(self, model)
        # A configured launcher brings its own live catalog, which a later override would replace.
        if self.app_server_command or not getattr(self, "session_model_reviews", False):
            return
        catalog = await asyncio.to_thread(_session_catalog, self)
        if catalog is not None:
            self.config_overrides.append(f"{_CATALOG_KEY}={json.dumps(str(catalog))}")

    return _prepare_launch_model_catalog


register(
    Patch(
        "omnigent.harnesses.codex_native.app_server",
        "CodexNativeAppServer._prepare_launch_model_catalog",
        _session_model_reviews,
        "aa9d4289a883b784",
        "Codex's reviewer uses a model that the session's connection has",
    )
)
