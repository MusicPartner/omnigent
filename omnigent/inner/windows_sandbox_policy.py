"""Fail closed for sandbox policy that Windows Job Objects cannot enforce.

The spec parser and validator already refuse these fields for ``windows_jobobject``; other
paths (an admin policy override, a direct ``resolve_sandbox`` call) reach the backend without
them, so the backend refuses too.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

_BACKEND = "windows_jobobject"


def unenforceable_policy_error(sandbox_spec: Any) -> str | None:
    """The validator's error for the first field a Job Object cannot enforce, or ``None``."""
    from omnigent.inner.sandbox_capabilities import (
        sandbox_credential_proxy_error,
        sandbox_egress_policy_error,
        sandbox_network_deny_error,
    )

    checks: tuple[tuple[bool, Callable[[], str | None]], ...] = (
        (
            not getattr(sandbox_spec, "allow_network", True),
            lambda: sandbox_network_deny_error(_BACKEND),
        ),
        (
            bool(getattr(sandbox_spec, "egress_rules", None)),
            lambda: sandbox_egress_policy_error(_BACKEND),
        ),
        (
            getattr(sandbox_spec, "credential_proxy", None) is not None,
            lambda: sandbox_credential_proxy_error(_BACKEND),
        ),
    )
    for requested, error in checks:
        if requested and (message := error()):
            return message
    for name in ("git_ssh", "tcp_egress"):
        if getattr(sandbox_spec, name, None):
            return f"{name} requires linux_bwrap or darwin_seatbelt for hard network enforcement"
    return None


def wrap_resolve(original: Callable[..., Any]) -> Callable[..., Any]:
    """Refuse unenforceable policy before the Job Object backend builds a policy."""

    @functools.wraps(original)
    def resolve(self: Any, spec: Any, cwd: Any, *args: Any, **kwargs: Any) -> Any:
        sandbox_spec = getattr(spec, "sandbox", None)
        if sandbox_spec is not None and (error := unenforceable_policy_error(sandbox_spec)):
            raise ValueError(error)
        return original(self, spec, cwd, *args, **kwargs)

    return resolve
