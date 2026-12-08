"""Fork-owned mock Anthropic Messages tests, kept out of the upstream test module."""

from __future__ import annotations

import httpx
import pytest

from tests.server.integration import mock_llm_server


@pytest.fixture(autouse=True)
def isolated_mock_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mock_llm_server, "_state", mock_llm_server.MockState())


async def test_request_capture_records_only_the_actual_anthropic_beta_header() -> None:
    beta = "context-1m-2025-08-07,interleaved-thinking-2025-05-14"
    payload = {
        "model": "claude-sonnet-4-20250514",
        "max_tokens": 8,
        "messages": [{"role": "user", "content": "capture-header-marker"}],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mock_llm_server.app), base_url="http://mock"
    ) as client:
        response = await client.post(
            "/v1/messages",
            json=payload,
            headers={"anthropic-beta": beta, "x-test-private": "not-captured"},
        )
        assert response.status_code == 200
        requests = await client.get("/mock/requests")

    assert requests.json()["requests"] == [{**payload, "_mock_headers": {"anthropic-beta": beta}}]
