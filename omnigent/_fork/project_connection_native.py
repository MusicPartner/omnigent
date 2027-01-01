"""What a project connection adds to a native Claude or Codex terminal launch.

The runner's launch config (Codex) and launch metadata (Claude) each carry one plan,
built from the session's routing labels. The launch asks it for the pieces a routed
session needs: the model, the environment to add and to strip, the Codex provider and
config overrides. An unrouted session gets upstream's values back unchanged.

A managed connection's key is fetched once per launch and reaches only the
harness process environment. When it cannot be fetched the launch is refused
(:class:`omnigent.project_connections.ProjectConnectionError`) rather than run
on another credential.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from omnigent.gateway_models import models_for_family
from omnigent.inference_config import HarnessInferenceBinding
from omnigent.model_routes import PreparedRoute
from omnigent.project_config_isolation import claude_config_dir_env
from omnigent.project_connections import (
    MANAGED_CONNECTION_LABEL_KEY,
    PROJECT_CONNECTION_LABEL_KEY,
    ProjectConnectionError,
    ambient_credentials_to_strip,
    load_settings_value,
    merge_claude_settings,
    split_routing_label,
    split_selector_args,
)
from omnigent.runner.harness_connection import delivered_connection, prepare_connection
from omnigent.runner.managed_connection_delivery import (
    BROKER_PROVIDER,
    CODEX_PROVIDER_ID,
    DeliveredConnection,
    claude_key_env_name,
    claude_model_for,
    claude_settings_env,
    codex_config_overrides,
    codex_model_entry,
    fetch_managed_connection,
    pin_claude_settings_env,
)
from omnigent.runtime.launch_contributions import (
    LaunchRequest,
    LaunchStage,
    NativeLaunchPlan,
    compose_native,
    route_request,
)

if TYPE_CHECKING:
    from omnigent.harnesses.codex_native.app_server import NativeCodexLaunch
    from omnigent.inner.datamodel import TerminalEnvSpec

# Log calls that report a failed native terminal start with a stack.
_START_FAILURE_LOGGERS = frozenset({"_launch_native_terminal", "_ensure_native_terminal"})


class _ConnectionLaunchPlan:
    """The routing one native launch carries, and the route prepared for it."""

    #: The harness family this launch runs, e.g. ``"claude"``.
    family: ClassVar[str]

    def __init__(self, session_id: str = "", labels: object = None) -> None:
        """
        :param session_id: The session starting, e.g. ``"conv_abc123"``.
        :param labels: The session's labels as the launch read them; without routing
            labels the plan changes nothing.
        """
        self._labels: Mapping[str, str] = labels if isinstance(labels, Mapping) else {}
        #: The session's routing labels, empty for an unrouted session.
        self.routing: dict[str, str] = {
            key: self._labels[key]
            for key in (PROJECT_CONNECTION_LABEL_KEY, MANAGED_CONNECTION_LABEL_KEY)
            if self._labels.get(key)
        }
        self._session_id = session_id
        self._route: PreparedRoute | None = None

    @property
    def managed(self) -> bool:
        """Whether a managed connection serves this launch."""
        return MANAGED_CONNECTION_LABEL_KEY in self.routing

    def binding(self, host: HarnessInferenceBinding | None) -> HarnessInferenceBinding | None:
        """The model binding of this launch: the managed connection's, else *host*.

        The connection's own list resolves the pick, so the catalog of the host's login
        neither checks it nor supplies a default. There is no allowlist: an id the list
        does not name reaches the gateway as it is.

        :param host: The host's inference binding for the harness.
        """
        return HarnessInferenceBinding(BROKER_PROVIDER) if self.managed else host

    @property
    def _project_connection(self) -> str | None:
        return self.routing.get(PROJECT_CONNECTION_LABEL_KEY)

    @property
    def _subscription(self) -> bool:
        # A subscription connection runs on the host's own login.
        return self._route is not None and self._route.own_login

    async def _fetch(self) -> DeliveredConnection:
        """Prepare this launch's route as the SDK harnesses do, with a fresh key."""
        connection_id = self.routing[MANAGED_CONNECTION_LABEL_KEY]
        self._route = await prepare_connection(
            route_request(self._session_id, f"{self.family}-native", self._labels),
            self.family,
            connection_id,
            fetch=fetch_managed_connection,
        )
        return delivered_connection(self._route, self.family, connection_id)

    def _compose(self, env: Mapping[str, str]) -> NativeLaunchPlan:
        """Compose what the registered features add to this session's launch over *env*.

        :raises RuntimeError: When a routed launch would keep the host's own credentials.
        """
        harness = f"{self.family}-native"
        plan = compose_native(
            LaunchRequest(
                LaunchStage.NATIVE_SESSION,
                harness,
                harness,
                self._session_id,
                env,
                labels=self._labels,
                route=self._route,
            )
        )
        credentials = ambient_credentials_to_strip(self.family)
        if self.routing and plan.env_unset.isdisjoint(credentials):
            # Fail closed: the launch would send the host's own credentials to the gateway.
            raise RuntimeError("A routed native launch must remove the host's own credentials.")
        return plan


class ClaudeLaunchPlan(_ConnectionLaunchPlan):
    """A native Claude launch's project connection."""

    family = "claude"

    def __init__(self, session_id: str = "", labels: object = None) -> None:
        super().__init__(session_id, labels)
        self._settings_env: dict[str, str] = {}
        #: The variable that holds the connection's key; empty on the person's own login.
        self._key_env = ""
        self._settings_pinned = False

    async def launch_model(self, upstream_model: str | None, requested: str | None) -> str | None:
        """Fetch a managed connection's key and return the model the launch runs.

        :param upstream_model: The model upstream resolved, returned when unmanaged.
        :param requested: The session's pick, else the agent spec's model, or ``None``.
        :raises ProjectConnectionError: When the managed connection's key is unavailable.
        """
        if not self.managed:
            return upstream_model
        delivered = await self._fetch()
        self._settings_env = claude_settings_env(delivered)
        self._key_env = "" if delivered.subscription else claude_key_env_name(self._session_id)
        return claude_model_for(delivered, requested)

    def pin_settings(self, claude_args: list[str]) -> list[str]:
        """The augmented launch args, with a routed launch's settings in Omnigent's file.

        Claude Code keeps only the last ``--settings``, Omnigent's own, so a routed
        launch's earlier ``--settings`` values are merged into that file and dropped
        from the args. A managed connection's endpoint and model are pinned in its
        ``env``, so no user or repository settings file can redirect the managed key. The
        file's key helper gives that key, and no other helper or token replaces it.

        :param claude_args: What ``augment_claude_args`` returned for this launch.
        :raises ProjectConnectionError: When a routed settings file cannot be read as JSON.
        """
        self._settings_pinned = True
        values = split_selector_args(claude_args, "claude")[1] if self.managed else []
        if len(values) > 1:
            from omnigent.harnesses.claude_native.bridge import _write_json_file

            merged = merge_claude_settings(load_settings_value(values[-1]), values[:-1])
            try:
                _write_json_file(Path(values[-1]), merged)
            except OSError as exc:
                raise ProjectConnectionError(
                    f"The Claude settings file {values[-1]!r} cannot be written: {exc}"
                ) from exc
            claude_args = _keep_last_settings(claude_args)
        pin_claude_settings_env(claude_args, self._settings_env, key_env=self._key_env)
        return claude_args

    async def terminal(self, spec: TerminalEnvSpec, bridge_dir: Path) -> TerminalEnvSpec:
        """*spec* with the environment this session's launch contributors compose over it.

        An isolated session also gets its own config directory without the user's sign-in
        (their settings and MCP servers carry over); a subscription connection keeps the
        host's.

        :param spec: The Claude terminal upstream built.
        :param bridge_dir: The session's bridge directory.
        :raises RuntimeError: When a routed launch skipped :meth:`pin_settings`.
        """
        if self.routing and not self._settings_pinned:
            # Fail closed: without the pin a settings file could redirect the managed key.
            raise RuntimeError("A routed Claude launch must call pin_settings on its args.")
        isolated = split_routing_label(self._project_connection) == ("claude", True)
        config_dir = (
            await asyncio.to_thread(claude_config_dir_env, bridge_dir)
            if isolated and not self._subscription
            else {}
        )
        if config_dir:
            await asyncio.to_thread(
                _carry_resumed_transcript, spec.args, Path(config_dir["CLAUDE_CONFIG_DIR"])
            )
        if self._settings_env:
            from omnigent.harnesses.claude_native.bridge import record_model_vocabulary

            # Upstream recorded the host's model names; a later pick must use the connection's.
            await asyncio.to_thread(
                record_model_vocabulary,
                bridge_dir,
                launch_env=self._settings_env,
                launch_model=None,
            )
        # The terminal removes ``env_unset`` last, so a name a contributor set must leave it.
        kept = {name: value for name, value in spec.env.items() if name not in spec.env_unset}
        composed = self._compose({**kept, **config_dir})
        env = dict(composed.env or {})
        if self._key_env:
            # Claude Code takes a token in any settings file before one in its environment.
            env[self._key_env] = env.pop("ANTHROPIC_AUTH_TOKEN")
        unset = dict.fromkeys((*spec.env_unset, *sorted(composed.env_unset)))
        return dataclasses.replace(
            spec, env=env, env_unset=[name for name in unset if name not in env]
        )


def _carry_resumed_transcript(claude_args: Sequence[str], config_dir: Path) -> None:
    """Copy the transcript a fork or rewind resumes into the private Claude folder.

    Upstream writes it to the host's own Claude folder, which an isolated session never reads.
    A transcript the session already has there is its own, and stays.
    """
    from omnigent.harnesses.claude_native.main import _find_claude_transcript
    from omnigent.project_config_isolation import own_folder

    if "--resume" not in claude_args[:-1]:
        return
    source = _find_claude_transcript(claude_args[claude_args.index("--resume") + 1])
    if source is None:
        return
    target = own_folder(own_folder(config_dir / "projects") / source.parent.name) / source.name
    if not target.exists():
        # Replaced in one step: Claude would resume half a copy, and later starts would keep it.
        partial = target.with_name(f"{target.name}.tmp")
        partial.unlink(missing_ok=True)
        shutil.copy2(source, partial)
        os.replace(partial, target)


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


class CodexLaunchPlan(_ConnectionLaunchPlan):
    """A native Codex launch's project connection."""

    family = "codex"

    _launch: NativeCodexLaunch | None = None
    #: The fetched connection and its models, the session's first; for the approval reviewer.
    _reviewed: tuple[DeliveredConnection, list[str]] | None = None

    def routed(self, launch: NativeCodexLaunch) -> NativeCodexLaunch:
        """*launch* naming the managed provider first, so rollouts and resumes use it.

        Codex refuses a provider change on resume, and the managed provider's overrides
        replace the login's own pin, so a managed session always names the managed one.

        :param launch: The launch upstream resolved, returned when unmanaged.
        """
        if not self.managed:
            return launch
        pin = f"model_provider={json.dumps(CODEX_PROVIDER_ID)}"
        self._launch = dataclasses.replace(
            launch, config_overrides=[pin, *launch.config_overrides]
        )
        return self._launch

    async def restamp_clone(self, rollout: Path | None) -> None:
        """Name the managed provider in a rollout cloned from the fork's source.

        The clone keeps the source's provider; Codex refuses a provider change on resume.

        :param rollout: The cloned rollout, or ``None`` when nothing was cloned.
        """
        if rollout is None or not self.managed:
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
        if not self.managed:
            return []
        delivered = await self._fetch()
        if self._launch is not None and not self._subscription:
            # The start holds this launch already, and only now is it known that the
            # connection's key signs in: a missing Codex login must not fail the first message.
            object.__setattr__(self._launch, "login_required", False)
            object.__setattr__(self._launch, "summary", "the project's connection")
        picked = codex_model_entry(delivered, model_pick)
        offered = models_for_family(delivered.models, self.family)
        if models := [str(entry["id"]) for entry in (picked, *offered) if entry]:
            self._reviewed = (delivered, models)
        return codex_config_overrides(delivered, model_pick=model_pick)

    def apply_env(self, app_server: Any) -> None:
        """Give the app-server the environment this session's launch contributors compose.

        :param app_server: The built Codex app-server, before it starts.
        """
        app_server.env = self._compose(app_server.env).env
        # A connection on own login needs the Codex login the isolated home links to.
        app_server.drop_credential_files = (
            split_routing_label(self._project_connection) == ("codex", True)
            and not self._subscription
        )
        # On the person's own login Codex keeps its own reviewer.
        app_server.reviewed_connection = None if self._subscription else self._reviewed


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
