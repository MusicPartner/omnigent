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
import re
import tempfile
from collections.abc import Awaitable, Callable, Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnigent._fork.patches import Patch, register
from omnigent.gateway_models import backing_name, model_families
from omnigent.models.model_fallbacks import CODEX_APPROVAL_REVIEWER

if TYPE_CHECKING:
    from omnigent.runner.managed_connection_delivery import DeliveredConnection

_logger = logging.getLogger(__name__)

_REVIEWER_MODEL = CODEX_APPROVAL_REVIEWER.model_ids[0]
_CODEX_REVIEWER = "codex-auto-review"
_CATALOG_KEY = "model_catalog_json"
_CATALOG_FILE = "connection_model_catalog.json"
_PROBE_SECONDS = 30
_PLAN_SECTIONS = re.compile(
    r"^## (?:Planning|`update_plan`)\s*\n.*?(?=^##? |\Z)", re.MULTILINE | re.DOTALL
)
# The prompt probe asks no model anything; this provider makes sure that it cannot.
_NO_PROVIDER = (
    'model_provider="none"',
    'model_providers.none={name="none",base_url="http://127.0.0.1:9/v1",wire_api="responses"}',
)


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


def _unlisted_entry(
    slug: str, reviewer: str | None, prompt: str, auto_review: object
) -> dict[str, Any]:
    """What Codex assumes for a model it does not list, plus who reviews and by which policy."""
    from omnigent.util.reasoning_effort import CODEX_NATIVE_EFFORTS

    return {
        "slug": slug,
        "display_name": slug,
        "description": None,
        # Codex checks no effort of an unlisted model, so the entry must refuse none.
        "supported_reasoning_levels": [
            {"effort": effort, "description": ""} for effort in CODEX_NATIVE_EFFORTS
        ],
        "shell_type": "unified_exec",
        "visibility": "none",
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
        "model_messages": {"instructions_template": prompt, "auto_review": auto_review},
        "auto_review_model_override": reviewer,
    }


def reviewed_catalog(
    catalog: dict[str, Any], connection: DeliveredConnection, models: Sequence[str], prompt: str
) -> dict[str, Any]:
    """*catalog* in which the connection's reviewer reviews, and no person can pick it.

    :param models: The session's model, then the others a person can change to.
    :param prompt: The instructions Codex gives a model it does not list.
    """
    reviewer = reviewer_model(connection, models[0])
    assert reviewer is not None
    auto_review = next(
        (
            (entry.get("model_messages") or {}).get("auto_review")
            for entry in catalog["models"]
            if entry["slug"] == _CODEX_REVIEWER
        ),
        None,
    )
    entries = []
    for entry in catalog["models"]:
        if entry["slug"] == _CODEX_REVIEWER:
            continue
        chosen = entry.get("auto_review_model_override")
        # Someone's own choice stays when it is written as this gateway takes ids.
        if not chosen or chosen == _CODEX_REVIEWER or _prefix(chosen) != _prefix(reviewer):
            entry = {**entry, "auto_review_model_override": reviewer}
        if backing_name(entry["slug"]) == _REVIEWER_MODEL:
            messages = dict(entry.get("model_messages") or {})
            messages["auto_review"] = auto_review or messages.get("auto_review")
            entry = {**entry, "visibility": "hide", "model_messages": messages}
        entries.append(entry)
    added = {}
    for model in (*models, reviewer):
        if not _is_listed(catalog, model):
            # ``openai:`` also covers an id that a person types.
            slug = _prefix(model) if _prefix(model).endswith(":") else model
            added[slug] = reviewer_model(connection, model)
    entries += [_unlisted_entry(slug, who, prompt, auto_review) for slug, who in added.items()]
    return {**catalog, "models": entries}


async def _unlisted_prompt(server: Any) -> str:
    """The instructions Codex gives a model it does not list; only a saved thread shows them."""
    from omnigent.harnesses.codex_native.app_server import _discovery_app_server_client

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        async with _discovery_app_server_client(
            codex_path=server.codex_path,
            env={**server.env, "CODEX_HOME": folder},
            cwd=Path(folder),
            client_name="omnigent-codex-prompt-probe",
            config_overrides=_NO_PROVIDER,
        ) as client:
            started: dict[str, Any] = await client.request(
                "thread/start", {"cwd": folder, "model": "unlisted"}
            )
            content = [{"type": "input_text", "text": "-"}]
            params: dict[str, object] = {
                "threadId": started["result"]["thread"]["id"],
                "items": [{"type": "message", "role": "user", "content": content}],
            }
            await client.request("thread/inject_items", params)
            (saved,) = Path(folder).rglob("*.jsonl")
            first = json.loads(saved.read_text(encoding="utf-8").splitlines()[0])
            return first["payload"]["base_instructions"]["text"]


async def _keeps_plan_sections(server: Any) -> bool:
    """Whether Codex gives *server* its plan instructions: with the plan tool or a catalog."""
    from omnigent.harnesses.codex_native.app_server import _discovery_app_server_client

    async with _discovery_app_server_client(
        codex_path=server.codex_path,
        env={**server.env, "CODEX_HOME": str(server.codex_home)},
        cwd=server.cwd,
        client_name="omnigent-codex-config-probe",
        config_overrides=server.config_overrides,
    ) as client:
        answer: dict[str, Any] = await client.request(
            "config/read", {"includeLayers": True, "cwd": str(server.cwd)}
        )
    result = answer["result"]
    if result["config"].get(_CATALOG_KEY):
        return True
    # The merged settings leave the plan tool out; of the layers the first one decides.
    tools = (
        (layer["config"].get("tools") or {}).get("update_plan") or {}
        for layer in result["layers"]
        if not layer.get("disabledReason")
    )
    return next((tool["enabled"] for tool in tools if "enabled" in tool), False)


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
        timeout=_PROBE_SECONDS,
        cwd=server.cwd,
    )
    if catalog is None:
        # Without its models Codex would review with the session's own.
        raise RuntimeError("Codex did not list its models. Start the session again.")
    try:
        async with asyncio.timeout(_PROBE_SECONDS):
            prompt, plans = await asyncio.gather(
                _unlisted_prompt(server), _keeps_plan_sections(server)
            )
        if not plans:
            prompt = _PLAN_SECTIONS.sub("", prompt)
        catalog = reviewed_catalog(catalog, connection, models, prompt)
    except Exception as error:  # noqa: BLE001 - whatever failed, no request may run unreviewed
        _logger.error(
            "Approval reviewer %s is not set, so automatic reviews will fail: %r",
            reviewer_model(connection, models[0]),
            error,
        )
        # A listed reviewer of Codex's own, which the gateway refuses, and not the session's model.
        refused = _unlisted_entry(_CODEX_REVIEWER, None, "", None)
        catalog = {**catalog, "models": [*catalog["models"], refused]}
    target = server.codex_home / _CATALOG_FILE
    await asyncio.to_thread(target.write_text, json.dumps(catalog), encoding="utf-8")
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
