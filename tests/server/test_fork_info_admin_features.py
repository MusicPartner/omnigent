"""``GET /v1/info`` tells the web which fork-only flags are on."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from omnigent.server.feature_flags import Feature, resolve_feature_flags

_FORK_WEB_FEATURES = (
    Feature.ACP_POLICY_ALL_TOOLS,
    Feature.AZURE_DEVOPS_SERVER,
    Feature.OUTBOUND_PRIVACY,
)


@pytest.mark.asyncio
async def test_info_reports_the_fork_web_flags_off_by_default(client: httpx.AsyncClient) -> None:
    resp = await client.get("/v1/info")

    assert resp.status_code == 200
    features = resp.json()["features"]
    for feature in _FORK_WEB_FEATURES:
        assert features[feature.value] is False
    # Always on: a client of an earlier build still asks.
    assert features["unattended_sessions"] is True


@pytest.mark.asyncio
async def test_info_reports_outbound_privacy_on_live(
    client: httpx.AsyncClient, app: FastAPI
) -> None:
    app.state.feature_flags = resolve_feature_flags({"OMNIGENT_FEATURES": "outbound_privacy"})

    features = (await client.get("/v1/info")).json()["features"]

    assert features["outbound_privacy"] is True
    assert features["azure_devops_server"] is False
