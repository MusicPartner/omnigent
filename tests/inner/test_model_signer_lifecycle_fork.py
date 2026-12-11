"""Fork-owned model signer lifecycle tests."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from tests.inner.test_model_signer_lifecycle import (
    _session,
    _Signer,
)


async def test_windows_signer_home_refuses_before_worker_spawn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    signer = _Signer([], public_dir=tmp_path / "signer")
    spawn = AsyncMock()
    prepare = Mock()
    monkeypatch.setattr("omnigent.inner.codex_executor.prepare_codex_worker", prepare)
    monkeypatch.setattr("omnigent.inner.codex_executor._create_subprocess_exec", spawn)
    session = _session(tmp_path, signer)

    with pytest.raises(OSError, match=r"unsafe signer (session temp root|CODEX_HOME)"):
        await session.start()

    prepare.assert_not_called()
    spawn.assert_not_awaited()
    assert signer.closed
    assert session._codex_home_dir is None
