"""Windows backend for ``omni host enable`` / ``omni host disable``, and the host status line."""

# ruff: noqa: ARG001

from __future__ import annotations

from typing import Any

from omnigent._fork.patches import Patch, register

_SERVICE = "omnigent.host.service"
_CLI = "omnigent.cli"


def _wrap(original: Any, windows_name: str, after: Any = None) -> Any:
    import functools

    @functools.wraps(original)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        from omnigent.host import windows_service

        if windows_service.is_windows():
            result = getattr(windows_service, windows_name)(*args, **kwargs)
            if after is not None:
                after(result)
            return result
        return original(*args, **kwargs)

    return wrapper


def _validate(original: Any, module: Any) -> Any:
    return _wrap(original, "validate")


def _announce_reenabled(service: Any) -> None:
    import click

    if service.reenabled_in_startup_apps:
        click.echo("Autostart was turned back on in Windows Startup apps.")


def _enable(original: Any, module: Any) -> Any:
    return _wrap(original, "enable", after=_announce_reenabled)


def _disable(original: Any, module: Any) -> Any:
    return _wrap(original, "disable")


def _daemon_status(original: Any, module: Any) -> Any:
    import functools

    @functools.wraps(original)
    def wrapper(payloads: Any) -> Any:
        import click

        from omnigent.host import windows_service

        original(payloads)
        if windows_service.is_windows():
            click.echo(windows_service.autostart_summary())

    return wrapper


for _module, _name, _factory, _fingerprint, _reason in (
    (
        _SERVICE,
        "validate_user_host_service",
        _validate,
        "d1824a5f6b3e5ced",
        "install the host as a logon entry in the user's Run key on Windows",
    ),
    (
        _SERVICE,
        "enable_user_host_service",
        _enable,
        "c1b0cc6ac3c4a055",
        "install the host as a logon entry in the user's Run key on Windows",
    ),
    (
        _SERVICE,
        "disable_user_host_service",
        _disable,
        "b27df71d84f4e3e4",
        "install the host as a logon entry in the user's Run key on Windows",
    ),
    (
        _CLI,
        "_echo_daemon_payloads",
        _daemon_status,
        "1cbceb99383005f8",
        "show whether the logon entry is on in Windows Startup apps in host status",
    ),
):
    register(Patch(_module, _name, _factory, _fingerprint, _reason))
