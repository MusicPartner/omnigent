"""A Copilot session reports what it supports and applied, and the server honours it."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from copilot.session_events import PermissionMode, SessionMode

from omnigent._fork import copilot_capabilities as caps
from omnigent._fork.copilot_modes import ACP_MODE_PREFIX
from omnigent._fork.unattended import EXECUTION, execution_label


def sdk_session(
    *,
    assisted: bool = True,
    bypass: bool = True,
    mode: SessionMode = SessionMode.INTERACTIVE,
    applied: str | None = "assisted",
    unsupported: bool = False,
) -> SimpleNamespace:
    rpc = SimpleNamespace(
        permissions=SimpleNamespace(
            get_capabilities=AsyncMock(
                side_effect=RuntimeError("old runtime") if unsupported else None,
                return_value=SimpleNamespace(
                    assisted_approval=assisted, bypass_permissions=bypass
                ),
            )
        ),
        mode=SimpleNamespace(get=AsyncMock(return_value=mode)),
        fleet=object(),
    )
    result = None
    if applied:
        result = SimpleNamespace(mode=PermissionMode(applied), success=True, reason=None)
    return SimpleNamespace(rpc=rpc, permission_mode_result=result)


@pytest.mark.parametrize(
    "kwargs,permission,execution,applied",
    [
        (
            {},
            ("manual", "assisted", "allow-all"),
            ("agent", "plan", "autopilot"),
            ("assisted", "agent"),
        ),
        (
            {"assisted": False},
            ("manual", "allow-all"),
            ("agent", "plan", "autopilot"),
            ("assisted", "agent"),
        ),
        (
            {"bypass": False, "mode": SessionMode.PLAN, "applied": None},
            ("manual", "assisted"),
            ("agent", "plan", "autopilot"),
            (None, "plan"),
        ),
        ({"unsupported": True}, ("manual",), ("agent",), ("assisted", None)),
    ],
)
async def test_sdk_capabilities_come_from_the_runtime(
    kwargs: dict, permission: tuple, execution: tuple, applied: tuple
) -> None:
    record = await caps.sdk_capabilities(sdk_session(**kwargs))
    assert (record.permission, record.execution) == (permission, execution)
    assert (record.applied_permission, record.applied_execution) == applied
    assert record.subagents and record.backend == "sdk"
    assert record.fleet is not kwargs.get("unsupported", False)


def mode_option(*offered: str, current: str = "agent") -> dict:
    return {
        "id": "mode",
        "currentValue": f"{ACP_MODE_PREFIX}{current}",
        "options": [{"value": f"{ACP_MODE_PREFIX}{name}", "name": name} for name in offered],
    }


@pytest.mark.parametrize(
    "option,execution,applied",
    [
        (
            mode_option("agent", "plan", "autopilot", current="plan"),
            ("agent", "plan", "autopilot"),
            "plan",
        ),
        (mode_option("agent"), ("agent",), "agent"),
        (None, (), None),
    ],
)
def test_acp_capabilities_come_from_the_advertised_mode_option(
    option: dict | None, execution: tuple, applied: str | None
) -> None:
    record = caps.acp_capabilities(option, "allow-all")
    assert record.execution == execution
    assert record.applied_execution == applied
    assert record.applied_permission == "allow-all"
    assert record.permission == caps.PERMISSION_MODES
    assert not record.subagents and not record.fleet


def test_label_fits_a_session_label_and_round_trips() -> None:
    record = caps.acp_capabilities(mode_option("agent", "plan", "autopilot"), "allow-all")
    label = record.to_label()
    assert len(label) <= 256
    assert json.loads(label)["applied"] == ["allow-all", "agent"]
    assert caps.offered_execution_modes({caps.LABEL: label}) == ("agent", "plan", "autopilot")


@pytest.mark.parametrize("labels", [{}, {caps.LABEL: "not json"}, {caps.LABEL: "{}"}])
def test_a_session_without_a_record_offers_everything(labels: dict) -> None:
    assert caps.offered_execution_modes(labels) is None
    assert execution_label("copilot", "autopilot", labels) == {EXECUTION: "autopilot"}


def test_a_reported_record_refuses_a_mode_the_session_lacks() -> None:
    labels = {caps.LABEL: caps.acp_capabilities(mode_option("agent"), "manual").to_label()}
    assert execution_label("acp:copilot-cli", "agent", labels) == {EXECUTION: "agent"}
    with pytest.raises(Exception, match="offers execution modes"):
        execution_label("acp:copilot-cli", "plan", labels)


async def test_the_runner_stores_the_label_once_and_survives_a_failure() -> None:
    caps._posted.clear()
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(500 if len(sent) == 1 else 200, json={})

    async with httpx.AsyncClient(
        base_url="http://server.example", transport=httpx.MockTransport(handler)
    ) as client:
        await caps.post_capabilities(client, "conv_a", "label")
        await caps.post_capabilities(client, "conv_a", "label")
        await caps.post_capabilities(client, "conv_a", "label")
    assert len(sent) == 2
    assert sent[0] == {"labels": {caps.LABEL: "label"}, "silent": True}


@pytest.mark.parametrize("labels", [{}, {caps.LABEL: "not json"}, {caps.LABEL: "{}"}])
def test_describe_is_empty_without_a_record(labels: dict) -> None:
    assert caps.describe(labels) is None


def test_describe_shows_applied_and_offered_modes() -> None:
    labels = {
        caps.LABEL: caps.acp_capabilities(mode_option("agent", "plan"), "assisted").to_label()
    }
    assert caps.describe(labels) == [
        "permission mode: assisted (offers manual, assisted, allow-all)",
        "execution mode: agent (offers agent, plan)",
    ]
