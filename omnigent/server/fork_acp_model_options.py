"""Pre-launch model options for one host-defined ACP agent (fork feature).

Upstream candidate: ``GET /v1/hosts/{id}/harnesses/{harness}/model-options``
canonicalizes ``acp:<slug>`` to ``acp`` before asking the host, so the host
cannot tell which ACP agent to probe. This adds
``GET /v1/hosts/{id}/acp-model-options/{slug}``, which forwards the full
``acp:<slug>`` key with the same ownership checks and response shape.
"""

from __future__ import annotations

import functools
import inspect
import re
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException, Request

ROUTE = "/hosts/{host_id}/acp-model-options/{slug}"
_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MAX_SLUG_LENGTH = 48


def wrap_create_hosts_router(original: Callable[..., APIRouter], module: Any) -> Any:
    """Add the ACP model-options route to the hosts router."""
    signature = inspect.signature(original)

    @functools.wraps(original)
    def create_hosts_router(*args: Any, **kwargs: Any) -> APIRouter:
        router = original(*args, **kwargs)
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        add_acp_model_options_route(
            router,
            module,
            host_registry=bound.arguments["host_registry"],
            host_store=bound.arguments["host_store"],
            auth_provider=bound.arguments["auth_provider"],
        )
        return router

    return create_hosts_router


def add_acp_model_options_route(
    router: APIRouter,
    module: Any,
    *,
    host_registry: Any,
    host_store: Any,
    auth_provider: Any,
) -> None:
    """Register ``GET /hosts/{host_id}/acp-model-options/{slug}`` on *router*."""

    @router.get(ROUTE)
    async def get_acp_model_options(request: Request, host_id: str, slug: str) -> Any:
        """Return the models one ACP agent advertises on the selected host."""
        if len(slug) > _MAX_SLUG_LENGTH or not _SLUG.fullmatch(slug):
            raise HTTPException(status_code=400, detail="invalid ACP agent slug")
        _host, conn = await module._connected_owned_host(
            request=request,
            host_id=host_id,
            auth_provider=auth_provider,
            host_registry=host_registry,
            host_store=host_store,
        )
        module._require_harness_setup_support(conn, "pre-launch model listing")
        result = await module._proxy_model_options(
            host_registry=host_registry, host_conn=conn, harness=f"acp:{slug}"
        )
        if result.get("status") != "ok":
            raise HTTPException(
                status_code=502,
                detail=str(result.get("error") or "host model-options lookup failed"),
            )
        models = result.get("models")
        routable = result.get("routable_models")
        error = result.get("error")
        return module.HostModelOptionsResponse(
            models=[m for m in models if isinstance(m, dict)] if isinstance(models, list) else [],
            routable_models=(
                [m for m in routable if isinstance(m, str)] if isinstance(routable, list) else []
            ),
            error=error if isinstance(error, str) and error else None,
        )
