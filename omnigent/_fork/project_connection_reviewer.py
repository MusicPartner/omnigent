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
from collections.abc import Awaitable, Callable, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register
from omnigent.gateway_models import backing_name, model_families
from omnigent.models.model_fallbacks import CODEX_APPROVAL_REVIEWER

if TYPE_CHECKING:
    from omnigent.runner.managed_connection_delivery import DeliveredConnection

_REVIEWER_MODEL = CODEX_APPROVAL_REVIEWER.model_ids[0]
_CODEX_REVIEWER = "codex-auto-review"
_CATALOG_KEY = "model_catalog_json"
_CATALOG_FILE = "connection_model_catalog.json"
_CATALOG_SECONDS = 30


def _prefix(model_id: str) -> str:
    return model_id.removesuffix(backing_name(model_id))


def without_reviewer(models: Iterable[dict[str, Any]]) -> tuple[dict[str, Any], ...]:
    """*models* without offering Codex the reviewer, unless a person saved it as a choice."""
    kept = []
    for model in models:
        if model.get("auto") and backing_name(str(model["id"])) == _REVIEWER_MODEL:
            model = {**model, "harnesses": [h for h in model_families(model) if h != "codex"]}
            if not model["harnesses"]:
                continue
        kept.append(model)
    return tuple(kept)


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


def _reviewed(entry: dict[str, Any], reviewer: str) -> dict[str, Any]:
    """*entry* naming *reviewer*, unless someone chose one written as this gateway takes ids."""
    chosen = entry.get("auto_review_model_override")
    if chosen and chosen != _CODEX_REVIEWER and _prefix(chosen) == _prefix(reviewer):
        return entry
    return {**entry, "auto_review_model_override": reviewer}


def reviewed_catalog(
    catalog: dict[str, Any], connection: DeliveredConnection, models: Sequence[str]
) -> dict[str, Any]:
    """*catalog* in which the connection's reviewer reviews, and no person can pick it.

    Codex lists no id with a provider prefix, so such a model gets a hidden copy of its own entry.

    :param models: The session's model, then the others a person can change to.
    """
    reviewer = reviewer_model(connection, models[0])
    assert reviewer is not None
    listed = {entry["slug"]: entry for entry in catalog["models"]}
    own = listed.pop(_CODEX_REVIEWER, {})
    auto_review = (own.get("model_messages") or {}).get("auto_review")
    if small := listed.get(_REVIEWER_MODEL):
        messages = dict(small.get("model_messages") or {})
        messages["auto_review"] = auto_review or messages.get("auto_review")
        listed[_REVIEWER_MODEL] = {**small, "visibility": "hide", "model_messages": messages}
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
    entries = [_reviewed(entry, reviewer) for entry in listed.values()]
    entries += [
        {**_reviewed(entry, who), "slug": slug, "visibility": "hide"}
        for slug, (entry, who) in added.items()
    ]
    return {**catalog, "models": entries}


async def _session_catalog(
    server: Any, connection: DeliveredConnection, models: Sequence[str]
) -> Path:
    """Write the session's own catalog, in which the connection's reviewer reviews."""
    import asyncio

    from omnigent.inner.codex_executor import _run_codex_debug_models

    overrides = [arg for override in server.config_overrides for arg in ("-c", override)]
    catalog = await asyncio.to_thread(
        _run_codex_debug_models,
        [server.codex_path, *overrides, "debug", "models"],
        env={**server.env, "CODEX_HOME": str(server.codex_home)},
        timeout=_CATALOG_SECONDS,
        cwd=server.cwd,
    )
    if catalog is None:
        # Without its models Codex would review with the session's own.
        raise RuntimeError("Codex did not list its models. Start the session again.")
    target = server.codex_home / _CATALOG_FILE
    reviewed = json.dumps(reviewed_catalog(catalog, connection, models))
    await asyncio.to_thread(target.write_text, reviewed, encoding="utf-8")
    return target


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
        catalog = await _session_catalog(self, *reviewed)
        self.config_overrides.append(f"{_CATALOG_KEY}={json.dumps(str(catalog))}")

    return _prepare_launch_model_catalog


register(
    Patch(
        "omnigent.harnesses.codex_native.app_server",
        "CodexNativeAppServer._prepare_launch_model_catalog",
        _connection_reviews,
        "aa9d4289a883b784",
        "a small fixed model reviews Codex's approval requests on a connection",
    )
)
