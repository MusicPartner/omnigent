"""On an inference-key connection, a small fixed model reviews Codex's approval requests.

"Approve for me" sends each request to a reviewer model. Codex's own choices do not work there:
a gateway refuses the id ``codex-auto-review``, and without it Codex reviews with the session's
own, expensive model. Codex takes another reviewer only from the catalog entry of the session's
model, so the session reads its own copy of the catalog that names it. Who decides, and that a
failed review runs nothing, stays Codex's.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import subprocess
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register
from omnigent.gateway_models import backing_name, model_families, models_for_family
from omnigent.models.model_fallbacks import CODEX_APPROVAL_REVIEWER

if TYPE_CHECKING:
    from omnigent.runner.managed_connection_delivery import DeliveredConnection

_REVIEWER_MODEL = CODEX_APPROVAL_REVIEWER.model_ids[0]
_CODEX_REVIEWER = "codex-auto-review"
_CATALOG_KEY = "model_catalog_json"
_CATALOG_FILE = "connection_model_catalog.json"
_FALLBACK_CATALOG_FILE = "connection_unavailable_catalog.json"
_CATALOG_SECONDS = 30
_SDK_CATALOG_SECONDS = 3
_logger = logging.getLogger(__name__)


def _prefix(model_id: str) -> str:
    return model_id.removesuffix(backing_name(model_id))


def without_reviewer(
    models: Iterable[dict[str, Any]], passthrough_families: Sequence[str]
) -> tuple[dict[str, Any], ...]:
    """Reserve the reviewer on inference-key connections."""
    offered = []
    for model in models:
        if backing_name(model["id"]) != _REVIEWER_MODEL:
            offered.append(model)
        elif not model.get("auto"):
            passthrough = [
                family for family in model_families(model) if family in passthrough_families
            ]
            if passthrough:
                offered.append({**model, "harnesses": passthrough})
    return tuple(offered)


def reviewer_model(connection: DeliveredConnection, model: str) -> str | None:
    """Who reviews for *model* on *connection*, or ``None`` when Codex chooses (own login).

    Written as *model* is. The connection need not list it: a person cannot choose it.
    """
    return None if connection.subscription else _prefix(model) + _REVIEWER_MODEL


def _is_listed(catalog: dict[str, Any], model: str) -> bool:
    """Whether Codex finds *model* in *catalog*: by prefix, also behind one ``name/``."""
    names = (model, model.partition("/")[2])
    return any(name.startswith(entry["slug"]) for name in names for entry in catalog["models"])


def _generic_entry(instructions: str, auto_review: object) -> dict[str, Any]:
    """What Codex assumes for a model it does not know, with *instructions* of one it does."""
    from omnigent.util.reasoning_effort import CODEX_NATIVE_EFFORTS

    return {
        "display_name": "",
        "description": None,
        # Codex checks no effort of an unknown model, so the entry must refuse none.
        "supported_reasoning_levels": [
            {"effort": effort, "description": ""} for effort in CODEX_NATIVE_EFFORTS
        ],
        "shell_type": "unified_exec",
        "supported_in_api": True,
        "priority": 99,
        "availability_nux": None,
        "upgrade": None,
        "include_apps_usage_instructions": False,
        "default_reasoning_summary": "auto",
        "support_verbosity": False,
        "default_verbosity": None,
        "apply_patch_tool_type": None,
        "truncation_policy": {"mode": "bytes", "limit": 10_000},
        "context_window": 272_000,
        "max_context_window": 272_000,
        "experimental_supported_tools": [],
        "base_instructions": instructions,
        "model_messages": {"instructions_template": instructions, "auto_review": auto_review},
    }


def reviewed_catalog(
    catalog: dict[str, Any], connection: DeliveredConnection, models: Sequence[str]
) -> dict[str, Any]:
    """*catalog* in which the connection's reviewer reviews, and no person can pick it.

    A provider-prefixed model missing from the catalog gets a hidden copy of its own entry.

    :param models: The session's model, then the others a person can change to.
    """
    reviewer = reviewer_model(connection, models[0])
    assert reviewer is not None
    listed = {entry["slug"]: entry for entry in catalog["models"]}
    own = listed.pop(_CODEX_REVIEWER, {})
    auto_review = (own.get("model_messages") or {}).get("auto_review")
    for slug, entry in listed.items():
        if backing_name(slug) == _REVIEWER_MODEL:
            messages = dict(entry.get("model_messages") or {})
            messages["auto_review"] = auto_review or messages.get("auto_review")
            listed[slug] = {**entry, "visibility": "hide", "model_messages": messages}
    # The generic entry has no code mode, so it takes the instructions of a model without one.
    plain = next((entry for entry in listed.values() if not entry.get("tool_mode")), {})
    generic = _generic_entry(plain.get("base_instructions") or "", auto_review)
    added: dict[str, tuple[dict[str, Any], str]] = {}
    for model in (*models, reviewer):
        prefix = _prefix(model)
        who = prefix + _REVIEWER_MODEL
        if prefix.endswith(":"):
            # Codex takes the longest slug that fits: this one covers an id that a person types.
            added[prefix] = (generic, who)
        if _is_listed(catalog, model):
            continue
        if source := listed.get(backing_name(model)):
            added[model] = (source, who)
        elif not prefix.endswith(":"):
            added[model] = (generic, who)
    entries = [{**entry, "auto_review_model_override": reviewer} for entry in listed.values()]
    entries += [
        {**entry, "auto_review_model_override": who, "slug": slug, "visibility": "hide"}
        for slug, (entry, who) in added.items()
    ]
    return {**catalog, "models": entries}


def _project_catalog(catalog: dict[str, Any], models: Sequence[str]) -> dict[str, Any]:
    """List gateway IDs for spawning and keep Codex's display names and metadata."""
    entries = {entry["slug"]: entry for entry in catalog["models"]}
    plain = next((entry for entry in entries.values() if not entry.get("tool_mode")), {})
    generic = _generic_entry(plain.get("base_instructions") or "", None)
    visible = dict.fromkeys(
        model for model in models if backing_name(model) not in {_REVIEWER_MODEL, _CODEX_REVIEWER}
    )
    for model in visible:
        backing = backing_name(model)
        source = (
            entries.get(model) or entries.get(backing) or entries.get(_prefix(model)) or generic
        )
        entries[model] = {
            **source,
            "slug": model,
            "display_name": source.get("display_name") or backing,
            "visibility": "list",
        }
    for slug, entry in entries.items():
        if slug not in visible and entry.get("visibility") == "list":
            entries[slug] = {**entry, "visibility": "hide"}
    return {**catalog, "models": list(entries.values())}


def _read_sdk_catalog(
    argv: Sequence[str], *, env: Mapping[str, str], timeout: float, cwd: Path | None = None
) -> dict[str, Any] | None:
    """Read the catalog without forwarding potentially sensitive CLI diagnostics."""
    from omnigent.inner import _proc
    from omnigent.inner.codex_executor import _valid_model_catalog

    try:
        result = _proc.run_isolated(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd=cwd,
            timeout=timeout,
        )
        catalog = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return catalog if _valid_model_catalog(catalog) else None


async def _session_catalog(
    home: Path,
    *,
    command: Sequence[str],
    overrides: Sequence[str],
    env: Mapping[str, str],
    cwd: Path,
    models: Sequence[str],
    reviewed: tuple[DeliveredConnection, Sequence[str]] | None = None,
) -> str:
    """Materialize the launch's catalog in its private Codex home."""
    import asyncio

    from omnigent.inner.codex_executor import _run_codex_debug_models

    catalog = await asyncio.to_thread(
        _run_codex_debug_models if reviewed is not None else _read_sdk_catalog,
        [
            *command,
            *(arg for override in overrides for arg in ("-c", override)),
            "debug",
            "models",
        ],
        env={**env, "CODEX_HOME": str(home)},
        timeout=_CATALOG_SECONDS if reviewed is not None else _SDK_CATALOG_SECONDS,
        cwd=cwd,
    )
    target = home / _CATALOG_FILE
    if catalog is not None:
        if reviewed is not None:
            catalog = reviewed_catalog(catalog, *reviewed)
        try:
            await asyncio.to_thread(
                target.write_text, json.dumps(_project_catalog(catalog, models)), encoding="utf-8"
            )
        except OSError:
            if reviewed is not None:
                raise
        else:
            return f"{_CATALOG_KEY}={json.dumps(str(target))}"
    if reviewed is not None:
        raise RuntimeError("Codex did not list its models. Start the session again.")

    _logger.warning(
        "Codex SDK could not prepare its project model catalog. "
        "Starting on the configured model without alternate Codex model choices."
    )
    target = home / _FALLBACK_CATALOG_FILE
    # Codex requires at least one entry even when no model should be offered.
    hidden = {**_generic_entry("", None), "slug": "catalog-unavailable", "visibility": "hide"}
    await asyncio.to_thread(target.write_text, json.dumps({"models": [hidden]}), encoding="utf-8")
    return f"{_CATALOG_KEY}={json.dumps(str(target))}"


def _connection_reviews(
    original: Callable[[Any, str | None], Awaitable[None]],
    _module: Any,
) -> Callable[[Any, str | None], Awaitable[None]]:
    @functools.wraps(original)
    async def _prepare_launch_model_catalog(self: Any, model: str | None) -> None:
        await original(self, model)
        reviewed = getattr(self, "reviewed_connection", None)
        # A configured launcher brings its own live catalog, which a later override would replace.
        if reviewed is None or self.app_server_command:
            return
        models = models_for_family(reviewed[0].models, "codex")
        catalog = await _session_catalog(
            self.codex_home,
            command=(self.codex_path,),
            overrides=self.config_overrides,
            env=self.env,
            cwd=self.cwd,
            models=[entry["id"] for entry in models],
            reviewed=reviewed,
        )
        self.config_overrides.append(catalog)

    return _prepare_launch_model_catalog


def _sdk_project_catalog(
    original: Callable[..., Awaitable[Any]], _module: Any
) -> Callable[..., Awaitable[Any]]:
    @functools.wraps(original)
    async def spawn(self: Any, overrides: Sequence[str], proc_env: dict[str, str]) -> Any:
        models = getattr(self, "project_catalog_models", None)
        if models is not None:
            home = self._codex_home_dir
            saved = getattr(self, "project_catalog_override", None)
            if saved is not None and saved[0] == home:
                _, catalog = saved
            else:
                catalog = await _session_catalog(
                    home,
                    command=(self._worker_launch.launch_path,),
                    overrides=overrides,
                    env=proc_env,
                    cwd=Path(self._cwd or os.getcwd()),
                    models=models,
                )
                self.project_catalog_override = (home, catalog)
            overrides = (*overrides, catalog)
        return await original(self, overrides, proc_env)

    return spawn


register(
    Patch(
        "omnigent.harnesses.codex_native.app_server",
        "CodexNativeAppServer._prepare_launch_model_catalog",
        _connection_reviews,
        "aa9d4289a883b784",
        "a small fixed model reviews Codex's approval requests on a connection",
    )
)
register(
    Patch(
        "omnigent.inner.codex_executor",
        "_CodexAppServerSession._spawn_and_initialize",
        _sdk_project_catalog,
        "d6c9657484339691",
        "Codex SDK spawns with the project's gateway model IDs",
        layer=-1,  # Probe with the final launch overrides.
    )
)
