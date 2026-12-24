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
                after(result, *args)
            return result
        return original(*args, **kwargs)

    return wrapper


def _validate(original: Any, module: Any) -> Any:
    return _wrap(original, "validate")


def _announce_enabled(service: Any, server_url: str | None) -> None:
    """Say what the user gets and end the command before upstream prints the registry value.

    ``omni host enable`` is the only caller, and only prints after this call.
    """
    import click

    click.echo("Omnigent now starts when you sign in to Windows, and is starting now.")
    if service.reenabled_in_startup_apps:
        click.echo("It was turned off in Windows Startup apps; that is on again.")
    click.echo(f"Server: {server_url or 'this computer only'}")
    click.echo(f"Log file: {service.log_path}")
    click.echo("To turn this off, run: omni host disable")
    raise click.exceptions.Exit(0)


def _enable(original: Any, module: Any) -> Any:
    return _wrap(original, "enable", after=_announce_enabled)


def _announce_disabled(service: Any) -> None:
    """Finish ``omni host disable`` as upstream does, without naming the registry value."""
    import click

    from omnigent import cli

    for record in cli._list_daemon_records():
        if not cli._pid_alive(record.pid):
            cli._delete_daemon_record(record)
    click.echo("Omnigent no longer starts when you sign in to Windows.")
    click.echo("The host it started is stopped.")
    click.echo("To turn this on again, run: omni host enable")
    raise click.exceptions.Exit(0)


def _disable(original: Any, module: Any) -> Any:
    return _wrap(original, "disable", after=_announce_disabled)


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
        "9a05ff4ce422d8ef",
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
