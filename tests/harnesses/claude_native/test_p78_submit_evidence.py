import pytest

from tests.harnesses.claude_native.test_claude_native_unverified_submit import (
    _ECHO_PANE,
    _EMPTY_PANE,
    _Clock,
    _confirm,
    _panes,
)
from tests.harnesses.claude_native.test_claude_native_unverified_submit import (
    clock as clock,
)


@pytest.mark.parametrize("echoes", [0, 1])
def test_missing_transcript_requires_new_echo(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, echoes: int
) -> None:
    _panes(monkeypatch, _EMPTY_PANE, _ECHO_PANE)
    if echoes:
        with pytest.raises(RuntimeError, match="delivery could not be confirmed"):
            _confirm(None, echoes=echoes)
    else:
        _confirm(None)
        assert clock.now > 0
