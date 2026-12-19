from typing import Any

import pytest

from omnigent.session_recovery import RECOVERY_NOTICE, RECOVERY_PROMPT
from tests.server.test_host_session_recovery import recovery as recovery


@pytest.mark.parametrize("custom", ["Check the checkpoint.", RECOVERY_PROMPT])
def test_custom_recovery_keeps_one_retry_warning(recovery: Any, custom: str) -> None:
    recovery.service.recovery_prompt = custom
    prompt = recovery.service.prompt(recovery.conv.host_id)
    assert custom in prompt
    assert prompt.count(RECOVERY_NOTICE) == 1
    assert prompt.count("Check any interrupted operation's outcome before repeating it.") == 1
