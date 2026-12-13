"""Fork-owned variant of the harness credential-proxy decoding test.

The bwrap policy resolver checks ``os.name`` as well as ``sys.platform``, so a
Windows host must fake both to resolve a Linux sandbox policy.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnigent.inner import bwrap_sandbox
from omnigent.inner.credential_proxy import prepare_credential_proxy_runtime
from omnigent.inner.datamodel import (
    CredentialProxyEntry,
    CredentialProxySpec,
    CredentialSourceSpec,
    OSEnvSandboxSpec,
    OSEnvSpec,
)
from omnigent.inner.os_env import _build_credential_proxy_parent_env
from omnigent.inner.sandbox import resolve_sandbox
from tests.inner.test_harness_sandbox_decoding import decode_sandbox  # noqa: F401


def test_harness_credential_proxy_resolves_parent_secret(
    decode_sandbox: Callable[[OSEnvSandboxSpec], OSEnvSandboxSpec],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sandbox = OSEnvSandboxSpec(
        type="linux_bwrap",
        write_paths=["."],
        egress_rules=["* api.example.com/**"],
        credential_proxy=CredentialProxySpec(
            entries=[
                CredentialProxyEntry(
                    host="api.example.com",
                    scheme="bearer",
                    source=CredentialSourceSpec(kind="env", env="TEST_PROXY_TOKEN"),
                    inject_env=["API_TOKEN"],
                )
            ]
        ),
    )
    decoded = decode_sandbox(sandbox)
    # Only resolve the policy; no bwrap process is spawned in this unit test.
    monkeypatch.setattr(bwrap_sandbox, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(bwrap_sandbox.os, "name", "posix")
    monkeypatch.setattr(bwrap_sandbox, "shutil", SimpleNamespace(which=lambda _: "/usr/bin/bwrap"))
    policy = resolve_sandbox(OSEnvSpec(sandbox=decoded), tmp_path)
    assert policy.active
    assert decoded == sandbox
    assert policy.credential_proxy is not None
    parent_env = _build_credential_proxy_parent_env(
        helper_env={},
        parent_env={"TEST_PROXY_TOKEN": "test-secret", "UNRELATED": "excluded"},
        spec=policy.credential_proxy,
    )
    assert parent_env == {"TEST_PROXY_TOKEN": "test-secret"}
    runtime = prepare_credential_proxy_runtime(policy.credential_proxy, parent_env=parent_env)
    assert runtime.rewrites[0].real_secret == "test-secret"
    assert runtime.helper_env_updates["API_TOKEN"].startswith("oa_cred_")
    assert "test-secret" not in runtime.helper_env_updates.values()
