"""``omnigent project connection``: bind a project to a harness's own model access.

A connection names a Codex ``--profile`` from the host's ``config.toml`` or a
Claude Code ``--settings`` file on the host. Omnigent stores the reference,
never a key. See :mod:`omnigent.project_connections`.
"""

from __future__ import annotations

import json
from typing import Any

import click

_SERVER_HELP = (
    "Omnigent server URL. Defaults to the configured server, or a local server already running."
)


def _call(server: str | None, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    """Send one request to the Omnigent server and return the decoded JSON.

    :param server: Explicit server URL, or ``None`` for the configured or local one.
    :param method: HTTP method, e.g. ``"PUT"``.
    :param path: Path under the server, e.g. ``"/v1/projects/p1"``.
    :param body: JSON body, if any.
    :raises click.ClickException: On an HTTP error, with the server's message.
    """
    import httpx

    from omnigent.chat import _remote_headers
    from omnigent.cli import (
        _load_effective_config,
        _resolve_attach_server_url,
        _trust_env_for,
    )
    from omnigent.host.local_server import ensure_local_omnigent_server
    from omnigent.util.server_url import ServerUrl

    resolved = _resolve_attach_server_url(server, _load_effective_config().get("server"))
    if resolved is None:
        resolved = ServerUrl(ensure_local_omnigent_server().url)
    base_url = resolved.api_base
    with httpx.Client(
        base_url=base_url,
        headers=_remote_headers(server_url=base_url, host_id=None, org_id=resolved.org_id),
        timeout=30.0,
        trust_env=_trust_env_for(base_url),
    ) as client:
        response = client.request(method, path, json=body)
    if response.status_code >= 400:
        try:
            detail = response.json().get("error", {}).get("message") or response.text
        except ValueError:
            detail = response.text
        raise click.ClickException(f"{response.status_code}: {detail}")
    return response.json()


def _require_connections(server: str | None) -> None:
    """Stop with a clear message when the server has project connections off.

    :param server: Explicit server URL, or ``None`` for the configured or local one.
    :raises click.ClickException: When ``features.project_connections`` is not true.
    """
    info = _call(server, "GET", "/v1/info")
    if not (info.get("features") or {}).get("project_connections"):
        raise click.ClickException(
            "Project connections are not enabled on this server. "
            "Start it with OMNIGENT_FEATURES=project_connections."
        )


def _show(project: dict[str, Any]) -> None:
    connections = (project.get("config") or {}).get("connections") or {}
    sessions = project.get("connection_sessions")
    if sessions and sessions.get("affected"):
        click.echo(
            f"{sessions['affected']} session(s) used the removed connection: "
            f"{sessions['restarted']} restarted, {sessions['stopped']} stopped, "
            f"{sessions['kept_running']} left running."
        )
    if not connections:
        click.echo(f"{project['name']}: no connections")
        return
    for family, connection in sorted(connections.items()):
        reference = connection.get("codex_profile") or connection.get("claude_settings")
        mode = "enforced" if connection.get("enforce", True) else "not enforced"
        click.echo(f"{project['name']}: {family} -> {reference} ({mode})")


@click.group("project")
def project_group() -> None:
    """Manage projects."""


@project_group.group("connection")
def connection_group() -> None:
    """Bind a project's sessions to a harness's own model access."""


@connection_group.command("show")
@click.argument("project_id")
@click.option("--server", default=None, help=_SERVER_HELP)
@click.option("--json", "as_json", is_flag=True, help="Print the project's connections as JSON.")
def connection_show(project_id: str, server: str | None, as_json: bool) -> None:
    """Show a project's connections.

    \b
    Example:
      omnigent project connection show proj_123
    """
    _require_connections(server)
    project = _call(server, "GET", f"/v1/projects/{project_id}")
    if as_json:
        click.echo(json.dumps((project.get("config") or {}).get("connections") or {}, indent=2))
    else:
        _show(project)


@connection_group.command("set")
@click.argument("project_id")
@click.option(
    "--harness",
    "family",
    type=click.Choice(["claude", "codex"]),
    required=True,
    help="Harness family the connection serves.",
)
@click.option("--profile", default=None, help="Codex profile name from the host's config.toml.")
@click.option(
    "--settings",
    default=None,
    metavar="FILE",
    help="Claude Code settings file on the host.",
)
@click.option(
    "--enforce/--no-enforce",
    default=True,
    show_default=True,
    help="Refuse to start a session that cannot apply the connection.",
)
@click.option("--server", default=None, help=_SERVER_HELP)
def connection_set(
    project_id: str,
    family: str,
    profile: str | None,
    settings: str | None,
    enforce: bool,
    server: str | None,
) -> None:
    """Bind a project to a Codex profile or a Claude Code settings file.

    \b
    Examples:
      omnigent project connection set proj_123 --harness codex --profile team-a
      omnigent project connection set proj_123 --harness claude --settings ~/team-a.json
    """
    if (profile is None) == (settings is None):
        raise click.UsageError("Pass exactly one of --profile (codex) or --settings (claude).")
    _require_connections(server)
    body: dict[str, Any] = {"enforce": enforce}
    if profile is not None:
        body["codex_profile"] = profile
    if settings is not None:
        body["claude_settings"] = settings
    _show(_call(server, "PUT", f"/v1/projects/{project_id}/connections/{family}", body))


@connection_group.command("clear")
@click.argument("project_id")
@click.option(
    "--harness",
    "family",
    type=click.Choice(["claude", "codex"]),
    required=True,
    help="Harness family whose connection to remove.",
)
@click.option("--server", default=None, help=_SERVER_HELP)
def connection_clear(project_id: str, family: str, server: str | None) -> None:
    """Remove a project's connection for one harness family."""
    _require_connections(server)
    _show(_call(server, "DELETE", f"/v1/projects/{project_id}/connections/{family}"))
