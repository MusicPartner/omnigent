"""Copilot SDK permission mode comes from the agent spec."""

import pytest

from omnigent.runtime.launch_contributions import wrap_build_spawn_env
from omnigent.runtime.workflow import _build_copilot_spawn_env
from omnigent.spec.types import ApiKeyAuth
from tests.runtime.test_copilot_spawn_env import _make_spec


@pytest.mark.parametrize("mode", [None, "auto", "bypassPermissions"])
def test_copilot_permission_mode_spawn_env(mode: str | None) -> None:
    spec = _make_spec(auth=ApiKeyAuth(api_key="fixture-token"))
    if mode is not None:
        spec.executor.config["permission_mode"] = mode

    env = wrap_build_spawn_env(lambda spec, harness: _build_copilot_spawn_env(spec))(
        spec, "copilot"
    )

    assert env.get("HARNESS_COPILOT_PERMISSION_MODE") == mode
