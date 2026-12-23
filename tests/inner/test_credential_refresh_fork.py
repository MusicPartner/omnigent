"""Fork-owned credential refresh tests."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from omnigent.inner.credential_proxy import (
    RefreshingSecretProvider,
)
from omnigent.inner.datamodel import (
    CredentialSourceSpec,
)
from omnigent.inner.sandbox import SandboxPolicy
from tests.inner.test_credential_refresh import (  # noqa: F401
    sandbox,
)


def _symlink_to(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError as exc:
        if sys.platform == "win32" and getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink creation requires Developer Mode or privilege")
        raise


def test_refresh_revalidates_rotation(
    tmp_path: Path,
    sandbox: SandboxPolicy,  # noqa: F811
) -> None:
    token = tmp_path / "token"
    token.write_text("initial")
    source = CredentialSourceSpec(kind="file", path=str(token), refresh_interval_seconds=60)
    clock = Mock(return_value=0.0)
    provider = RefreshingSecretProvider(source, parent_env={}, sandbox=sandbox, clock=clock)
    assert provider.resolve() == "initial"
    token.unlink()
    _symlink_to(token, sandbox.write_roots[0] / "replacement")
    clock.return_value = 60.0
    with pytest.raises(ValueError, match="sandbox-writable"):
        provider.resolve()


def test_refresh_requires_a_policy(tmp_path: Path) -> None:
    source = CredentialSourceSpec(
        kind="file", path=str(tmp_path / "token"), refresh_interval_seconds=60
    )
    with pytest.raises(ValueError, match="active sandbox policy"):
        RefreshingSecretProvider(source, parent_env={})
