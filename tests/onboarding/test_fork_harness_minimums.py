"""The minimums are one set of numbers: Settings and the start check name them."""

from __future__ import annotations

import pytest

from omnigent.onboarding import fork_harness_minimums as minimums
from omnigent.onboarding import harness_install
from omnigent.onboarding.fork_harness_state import (
    COPILOT_CLI_KEY,
    PROGRAMS,
    outdated_sentence,
)

_MINIMUMS = {
    harness_install.ANTHROPIC_FAMILY: minimums.CLAUDE_CODE_MIN_VERSION,
    harness_install.OPENAI_FAMILY: minimums.CODEX_MIN_VERSION,
    COPILOT_CLI_KEY: minimums.COPILOT_MIN_VERSION,
}


@pytest.mark.parametrize("key", sorted(_MINIMUMS))
def test_settings_and_the_start_check_name_the_same_minimum(key: str) -> None:
    spec = harness_install.harness_install_spec(key)
    assert spec is not None and spec.min_version == _MINIMUMS[key]
    for found in ("0.0.1", None):
        sentence = outdated_sentence(key, PROGRAMS[key].harness, found)
        assert f"{_MINIMUMS[key]} or newer is needed" in sentence
