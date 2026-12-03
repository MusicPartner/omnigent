"""The Job Object backend refuses sandbox policy it cannot enforce."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent.inner.datamodel import (
    CredentialProxySpec,
    OSEnvSandboxSpec,
    OSEnvSpec,
)
from omnigent.inner.windows_jobobject_sandbox import WindowsJobObjectSandboxBackend
from omnigent.inner.windows_sandbox_policy import unenforceable_policy_error


def _jobobject_spec(**fields: object) -> OSEnvSpec:
    return OSEnvSpec(sandbox=OSEnvSandboxSpec(type="windows_jobobject", **fields))


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"allow_network": False}, "network"),
        ({"egress_rules": ["example.com"]}, "egress"),
        ({"credential_proxy": CredentialProxySpec(entries=[])}, "credential"),
    ],
    ids=["network-deny", "egress-rules", "credential-proxy"],
)
def test_jobobject_resolve_refuses_unenforceable_policy(
    tmp_path: Path, fields: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        WindowsJobObjectSandboxBackend().resolve(_jobobject_spec(**fields), tmp_path)


@pytest.mark.parametrize("field", ["git_ssh", "tcp_egress"])
def test_hard_network_routes_are_unenforceable(field: str) -> None:
    sandbox_spec = SimpleNamespace(allow_network=True, **{field: [object()]})
    error = unenforceable_policy_error(sandbox_spec)
    assert error is not None
    assert field in error


def test_enforceable_policy_has_no_error() -> None:
    sandbox_spec = OSEnvSandboxSpec(
        type="windows_jobobject", read_paths=["."], write_paths=["."], allow_network=True
    )
    assert unenforceable_policy_error(sandbox_spec) is None


@pytest.mark.windows_only
def test_jobobject_resolve_passes_enforceable_policy_through(tmp_path: Path) -> None:
    policy = WindowsJobObjectSandboxBackend().resolve(
        _jobobject_spec(read_paths=[str(tmp_path)], write_paths=[str(tmp_path)]), tmp_path
    )
    assert policy.backend_type == "windows_jobobject"
    assert policy.allow_network is True
