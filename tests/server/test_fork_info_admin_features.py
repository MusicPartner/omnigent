"""``GET /v1/info`` tells the Admin page which fork-only sections to mount."""

from __future__ import annotations

import httpx
import pytest

from omnigent.server.feature_flags import Feature


@pytest.mark.asyncio
async def test_info_reports_the_admin_section_flags(client: httpx.AsyncClient) -> None:
    resp = await client.get("/v1/info")

    assert resp.status_code == 200
    features = resp.json()["features"]
    for feature in (Feature.ACP_POLICY_ALL_TOOLS, Feature.AZURE_DEVOPS_SERVER):
        assert isinstance(features[feature.value], bool)
