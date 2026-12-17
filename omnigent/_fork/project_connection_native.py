"""What a project connection adds to a native Claude or Codex terminal launch.

The runner's launch functions create one object per launch and ask it for the
pieces a routed session needs: the model, the environment to add and to strip,
the Codex provider and config overrides. An unrouted session gets upstream's
values back unchanged.

A managed connection's key is fetched once per launch and reaches only the
harness process environment. When it cannot be fetched the launch is refused
(:class:`omnigent.project_connections.ProjectConnectionError`) rather than run
on another credential.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Protocol

from omnigent.project_config_isolation import claude_config_dir_env
from omnigent.project_connections import (
    ProjectConnectionError,
    _load_settings_value,
    ambient_credentials_to_strip,
    merge_claude_settings,
    split_routing_label,
    split_settings_args,
)
from omnigent.runner.managed_connection_delivery import (
    CODEX_PROVIDER_ID,
    DeliveredConnection,
    claude_env,
    claude_model_for,
    claude_settings_env,
    codex_config_overrides,
    codex_env,
    fetch_managed_connection,
    pin_claude_settings_env,
)

# Log calls that report a failed native terminal start with a stack.
_START_FAILURE_LOGGERS = frozenset({"_launch_native_terminal", "_ensure_native_terminal"})


class _RoutedLaunch(Protocol):
    """The routing fields the runner's launch config and metadata both carry."""

    @property
    def project_connection(self) -> str | None: ...

    @property
    def managed_connection(self) -> str | None: ...


class ClaudeConnectionLaunch:
    """A native Claude launch's project connection.

    :param launch_metadata: The session's launch metadata with its routing labels.
    :param session_id: The session starting, e.g. ``"conv_abc123"``.
    :param server_url: The Omnigent server the runner fetches the key from.
    """

    def __init__(self, launch_metadata: _RoutedLaunch, session_id: str, server_url: str) -> None:
        self._project_connection = launch_metadata.project_connection
        self._managed_connection = launch_metadata.managed_connection
        self._session_id = session_id
        self._server_url = server_url
        self._delivered: DeliveredConnection | None = None
        self._env: dict[str, str] = {}
        self._settings_env: dict[str, str] = {}
        self._settings_pinned = False

    async def launch_model(self, upstream_model: str | None, requested: str | None) -> str | None:
        """Fetch a managed connection's key and return the model the launch runs.

        A managed connection's own models govern the pick, not the host's catalog.

        :param upstream_model: The model upstream resolved, returned when unmanaged.
        :param requested: The session's pick, else the agent spec's model, or ``None``.
        :raises ProjectConnectionError: When the managed connection's key is unavailable.
        """
        if self._managed_connection:
            self._delivered = await fetch_managed_connection(
                self._managed_connection, session_id=self._session_id, server_url=self._server_url
            )
            self._env = claude_env(self._delivered)
            self._settings_env = claude_settings_env(self._delivered)
            upstream_model = claude_model_for(self._delivered, requested)
        return upstream_model

    def pin_settings(self, claude_args: list[str]) -> list[str]:
        """The augmented launch args, with a routed launch's settings in Omnigent's file.

        Claude Code keeps only the last ``--settings``, Omnigent's own, so a routed
        launch's earlier ``--settings`` values are merged into that file and dropped
        from the args. A managed connection's endpoint and model are pinned in its
        ``env``, so no user or repository settings file can redirect the managed key.

        :param claude_args: What ``augment_claude_args`` returned for this launch.
        :raises ProjectConnectionError: When a routed settings file cannot be read as JSON.
        """
        self._settings_pinned = True
        values = split_settings_args(claude_args)[1] if self._project_connection else []
        if len(values) > 1:
            from omnigent.harnesses.claude_native.bridge import _write_json_file

            merged = merge_claude_settings(_load_settings_value(values[-1]), values[:-1])
            try:
                _write_json_file(Path(values[-1]), merged)
            except OSError as exc:
                raise ProjectConnectionError(
                    f"The Claude settings file {values[-1]!r} cannot be written: {exc}"
                ) from exc
            claude_args = _keep_last_settings(claude_args)
        pin_claude_settings_env(claude_args, self._settings_env)
        return claude_args

    @property
    def _subscription(self) -> bool:
        # A subscription connection runs on the host's own Claude login.
        return self._delivered is not None and self._delivered.subscription

    def env_unset(self, upstream: list[str]) -> list[str]:
        """*upstream* plus the family's ambient credentials the connection replaces.

        A subscription connection keeps its login token variable.

        :param upstream: The names upstream strips from the terminal's environment.
        """
        return [
            *upstream,
            *(
                name
                for name in ambient_credentials_to_strip(self._project_connection)
                if name not in self._env
                and not (self._subscription and name == "CLAUDE_CODE_OAUTH_TOKEN")
            ),
        ]

    async def terminal_env(self, bridge_dir: Path) -> dict[str, str]:
        """The environment the connection adds to the Claude terminal.

        A project-routed session gets its own config directory without the user's
        sign-in (their settings and MCP servers carry over); a subscription
        connection keeps the host's. Then the managed gateway and key.

        :param bridge_dir: The session's bridge directory.
        :raises RuntimeError: When a routed launch skipped :meth:`pin_settings`.
        """
        if (self._project_connection or self._managed_connection) and not self._settings_pinned:
            # Fail closed: without the pin a settings file could redirect the managed key.
            raise RuntimeError("A routed Claude launch must call pin_settings on its args.")
        isolated = split_routing_label(self._project_connection) == ("claude", True)
        config_dir = (
            await asyncio.to_thread(claude_config_dir_env, bridge_dir)
            if isolated and not self._subscription
            else {}
        )
        return {**config_dir, **self._env}


def _keep_last_settings(claude_args: list[str]) -> list[str]:
    """*claude_args* without each ``--settings`` before the last one, in their order."""
    spans: list[tuple[int, int]] = []
    index = 0
    while index < len(claude_args) and claude_args[index] != "--":
        arg = claude_args[index]
        width = 2 if arg == "--settings" and index + 1 < len(claude_args) else 1
        if width == 2 or arg.startswith("--settings="):
            spans.append((index, index + width))
        index += width
    dropped = {position for start, end in spans[:-1] for position in range(start, end)}
    return [arg for position, arg in enumerate(claude_args) if position not in dropped]


class CodexConnectionLaunch:
    """A native Codex launch's project connection.

    :param launch_config: The session's launch config with its routing labels.
    :param session_id: The session starting, e.g. ``"conv_abc123"``.
    :param server_url: The Omnigent server the runner fetches the key from.
    """

    def __init__(self, launch_config: _RoutedLaunch, session_id: str, server_url: str) -> None:
        self._project_connection = launch_config.project_connection
        self._managed_connection = launch_config.managed_connection
        self._session_id = session_id
        self._server_url = server_url
        self._delivered: DeliveredConnection | None = None

    @property
    def provider(self) -> str | None:
        """The provider id a managed session's rollouts and resumes name, else ``None``.

        A managed connection's provider override follows the login's pin, and Codex
        refuses a provider change on resume, so a managed session always names the
        managed provider. ``None`` leaves the choice to the resolved launch.
        """
        return CODEX_PROVIDER_ID if self._managed_connection else None

    async def restamp_clone(self, rollout: Path | None) -> None:
        """Name the managed provider in a rollout cloned from the fork's source.

        The clone keeps the source's provider; Codex refuses a provider change on resume.

        :param rollout: The cloned rollout, or ``None`` when nothing was cloned.
        """
        if rollout is None or not self._managed_connection:
            return
        from omnigent.harnesses.codex_native.app_server import (
            _restamp_codex_rollout_model_provider,
        )

        await asyncio.to_thread(_restamp_codex_rollout_model_provider, rollout, CODEX_PROVIDER_ID)

    async def config_overrides(self, model_pick: str | None) -> list[str]:
        """Fetch a managed connection's key and return its Codex ``-c`` overrides.

        The generated provider block names the env var that holds the key
        (:meth:`apply_env`) instead of the key.

        :param model_pick: The session's chosen model, or ``None``.
        :raises ProjectConnectionError: When the managed connection's key is unavailable.
        """
        if not self._managed_connection:
            return []
        self._delivered = await fetch_managed_connection(
            self._managed_connection, session_id=self._session_id, server_url=self._server_url
        )
        return codex_config_overrides(self._delivered, model_pick=model_pick)

    def apply_env(self, app_server: Any) -> None:
        """Strip the family's ambient credentials from the app-server and add the key.

        :param app_server: The built Codex app-server, before it starts.
        """
        for name in ambient_credentials_to_strip(self._project_connection):
            app_server.env.pop(name, None)
        subscription = self._delivered is not None and self._delivered.subscription
        # A connection on own login needs the Codex login the isolated home links to.
        app_server.drop_credential_files = (
            split_routing_label(self._project_connection) == ("codex", True) and not subscription
        )
        if self._delivered is not None:
            app_server.env.update(codex_env(self._delivered))


class _RefusalLogFilter(logging.Filter):
    """Keep a refused project connection out of the runner's error signal.

    A refusal is expected and its message is written for the person: the start
    failure's warning keeps its text without the stack, and the launch and ensure
    paths' own error record of the same refusal is dropped.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        exc_info = record.exc_info
        if not isinstance(exc_info, tuple) or not isinstance(exc_info[1], ProjectConnectionError):
            return True
        if record.funcName in _START_FAILURE_LOGGERS:
            return False
        record.exc_info = None
        return True


_refusal_log_filter = _RefusalLogFilter()


def quiet_refusal_logs(logger: logging.Logger) -> None:
    """Install the refusal filter on the runner's native launch *logger*, once."""
    if _refusal_log_filter not in logger.filters:
        logger.addFilter(_refusal_log_filter)
