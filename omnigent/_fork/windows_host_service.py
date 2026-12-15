"""Windows backend for ``omni host enable`` / ``omni host disable``."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_SERVICE = "omnigent.host.service"


def _wrap(original: Any, windows_name: str) -> Any:
    import functools

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        from omnigent.host import windows_service

        if windows_service.is_windows():
            return getattr(windows_service, windows_name)(*args, **kwargs)
        return original(*args, **kwargs)

    return wrapper


def _validate(original: Any, module: Any) -> Any:
    return _wrap(original, "validate")


def _enable(original: Any, module: Any) -> Any:
    return _wrap(original, "enable")


def _disable(original: Any, module: Any) -> Any:
    return _wrap(original, "disable")


for _name, _factory, _fingerprint in (
    ("validate_user_host_service", _validate, "d1824a5f6b3e5ced"),
    ("enable_user_host_service", _enable, "c1b0cc6ac3c4a055"),
    ("disable_user_host_service", _disable, "b27df71d84f4e3e4"),
):
    register(
        Patch(
            _SERVICE,
            _name,
            _factory,
            _fingerprint,
            "install the host as a logon entry in the user's Run key on Windows",
        )
    )
