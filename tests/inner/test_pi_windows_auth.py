"""Windows Pi gateway-auth helper runner returns tokens and redacts failures."""

from __future__ import annotations

import sys

import pytest

from omnigent.inner.pi_windows_auth import fetch_shell_command_token_windows
from omnigent.native.shell import shell_join


class _AuthError(OSError):
    pass


def _command(script: str) -> str:
    return shell_join([sys.executable, "-c", script])


async def test_returns_stripped_token() -> None:
    token = await fetch_shell_command_token_windows(
        _command("print('  tok  ')"), timeout_s=30, error_type=_AuthError
    )

    assert token == "tok"


@pytest.mark.parametrize(
    ("script", "error"),
    [
        (
            "import sys; print('secret'); print('secret', file=sys.stderr); sys.exit(1)",
            "command failed",
        ),
        ("print('  ')", "empty token"),
        ("import time; time.sleep(30)", "timed out"),
    ],
)
async def test_failures_are_typed_and_redacted(script: str, error: str) -> None:
    timeout_s = 0.5 if error == "timed out" else 30

    with pytest.raises(_AuthError, match=error) as failure:
        await fetch_shell_command_token_windows(
            _command(script), timeout_s=timeout_s, error_type=_AuthError
        )

    assert "secret" not in str(failure.value)


class _AuthTimeout(_AuthError):
    pass


async def test_timeout_raises_the_distinct_timeout_type() -> None:
    """A slow helper is distinguishable from a failed one, as on POSIX."""
    with pytest.raises(_AuthTimeout, match="timed out"):
        await fetch_shell_command_token_windows(
            _command("import time; time.sleep(30)"),
            timeout_s=0.5,
            error_type=_AuthError,
            timeout_error_type=_AuthTimeout,
        )

    with pytest.raises(_AuthError, match="command failed") as failure:
        await fetch_shell_command_token_windows(
            _command("import sys; sys.exit(1)"),
            timeout_s=30,
            error_type=_AuthError,
            timeout_error_type=_AuthTimeout,
        )
    assert not isinstance(failure.value, _AuthTimeout)
