"""A managed route as the Copilot SDK provider and the Copilot CLI environment (fork feature).

The Copilot SDK takes the route as its session ``provider``; the Copilot CLI agent
(``copilot --acp``) and native Copilot take it as their ``COPILOT_PROVIDER_*`` environment.
Mixed model-router connections also use a providers file to bind each model to its wire API.
The key stays in ``COPILOT_PROVIDER_API_KEY``; the file contains only a command to read it.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import logging
import os
import shlex
import sys
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from omnigent._platform import IS_WINDOWS
from omnigent.acp_builtin_agents import builtin_started_by
from omnigent.gateway_models import (
    copilot_model_for,
    is_copilot_auto,
    vendor_family,
    wire_api_for,
)
from omnigent.inner.copilot_cli_agent import COPILOT_PRIVACY_ENV
from omnigent.inner.copilot_provider import (
    KEY_ENV,
    PROVIDER_ENV,
    CopilotProviderError,
    provider_from_env,
    refused_copilot_option,
    route_family,
)
from omnigent.inner.executor import ExecutorConfig
from omnigent.inner.secret_env import remove_env_names, remove_env_prefix, set_env_values
from omnigent.model_routes import PreparedRoute, RoutedModelInfo
from omnigent.runtime.launch_contributions import (
    LaunchContribution,
    LaunchRequest,
    env_replacement,
)

_logger = logging.getLogger(__name__)

# Gateways behind managed connections speak the OpenAI API.
_PROVIDER_TYPE = "openai"
# The Copilot CLI reads these; any inherited value could redirect or override ours.
_CLI_PROVIDER_PREFIX = "COPILOT_PROVIDER_"
_CLI_PROVIDERS_CONFIG = "COPILOT_PROVIDERS_CONFIG"
_CLI_KEY = "COPILOT_PROVIDER_API_KEY"
_CLI_PROVIDERS = {wire: f"omnigent-{wire}" for wire in ("completions", "responses")}
_ACP_PROVIDER_FOLDER = "_copilot_provider_folder"
_ACP_CLI_MODEL = "_copilot_cli_model"
# Executor attributes: the model the next spawn should run, and the one the live agent runs.
_WANTED_MODEL_ATTR = "_copilot_wanted_model"
_SPAWNED_MODEL_ATTR = "_copilot_spawned_model"
# The mark of the stored token that an ACP agent was started with, and by session that of a
# terminal: a refusal of another sign-in is not about it.
STORED_TOKEN_ATTR = "_copilot_stored_token"
_terminal_tokens: dict[str, str] = {}


def route_model(route: PreparedRoute, requested: str | None) -> str | None:
    """The model of *route* that Copilot runs for *requested*; see ``copilot_model_for``."""
    if requested and requested not in route.models:
        provider, _, model = requested.partition("/")
        if provider in _CLI_PROVIDERS.values():
            requested = model
    return copilot_model_for(offered_models(route), requested)


def offered_models(route: PreparedRoute) -> list[dict[str, Any]]:
    """The models of *route* as ``copilot_model_for`` takes them."""
    return [{"id": name, "default": info.default} for name, info in route.models.items()]


def auto_refusal(
    route: PreparedRoute, model: str | None, agent: str = "GitHub Copilot"
) -> str | None:
    """Why *agent* cannot start on *model*, when it is ``auto`` with no default to run instead.

    The CLI would ask the GitHub account for it, and the gateway does not know the name.
    """
    if not is_copilot_auto(model) or model in route.models:
        return None
    return (
        f"{agent} was not started: the model auto needs a default model, and the project's "
        "connection offers no models. Add them under Settings > Model connections, then start "
        "the session again."
    )


def _no_model_refusal(model: str | None, agent: str) -> str | None:
    """Why *agent* cannot start without a model: the CLI needs one for a connection.

    *model* is ``None`` only when none was picked and the connection offers none.
    """
    if model:
        return None
    return (
        f"{agent} was not started: the project's connection offers no models and none was "
        "picked. Add them under Settings > Model connections, then start the session again."
    )


def _model_info(route: PreparedRoute, model: str | None) -> RoutedModelInfo | None:
    return route.models.get(model) if model else None


def route_wire_api(route: PreparedRoute, model: str | None) -> str:
    """Copilot's name for the model's API: ``"responses"`` or ``"completions"``."""
    info = _model_info(route, model)
    wire = info.wire_api if info else None
    # The model router translates Responses for any provider. Its chat API refuses
    # Responses-only models (MAI) and Copilot's Gemini ``tool_choice``.
    family = route.provider.families.get("openai") if route.provider else None
    if model and family and "/model-router" in (family.base_url or ""):
        vendor = vendor_family(model)
        if vendor in ("google", "other") or (vendor == "openai" and wire is None):
            return "responses"
    if info is None and model:
        provider = "azure" if model.lower().startswith(("azure:", "azure/")) else None
        wire = wire_api_for(vendor_family(model), provider=provider)
    return "responses" if wire == "responses" else "completions"


def sdk_provider_config(route: PreparedRoute, model: str | None) -> dict[str, Any]:
    """The settings used to build Copilot SDK inference options for *model*.

    :param route: The session's route.
    :param model: The session's model.
    :raises CopilotProviderError: See :func:`auto_refusal`.
    """
    if refusal := auto_refusal(route, model, "GitHub Copilot without a terminal"):
        raise CopilotProviderError(refusal)
    family = route_family(route)
    info = _model_info(route, model)
    config: dict[str, Any] = {
        "type": _PROVIDER_TYPE,
        "base_url": family.base_url,
        "api_key": family.api_key,
        "wire_api": route_wire_api(route, model),
        "vision": info is not None and info.vision,
    }
    if info is not None and info.max_prompt_tokens is not None:
        config["max_prompt_tokens"] = info.max_prompt_tokens
    if route.headers:
        config["headers"] = dict(route.headers)
    return config


def sdk_other_models(route: PreparedRoute, model: str | None) -> list[dict[str, Any]]:
    """The connection's other models, when a sub-agent needs one over another API.

    A provider speaks one API, so ``_byok_inference`` names one more for them. Empty when the
    session's API serves every model: the session then names its own model only.
    """
    wire = route_wire_api(route, model)
    if all(route_wire_api(route, name) == wire for name in route.models):
        return []
    return [
        {**sdk_provider_config(route, name), "id": name} for name in route.models if name != model
    ]


def cli_provider_env(
    route: PreparedRoute, model: str | None, agent: str = "GitHub Copilot"
) -> dict[str, str]:
    """The Copilot CLI ``COPILOT_PROVIDER_*`` environment for *model*.

    :param route: The session's route.
    :param model: The model to run; ``None`` names none.
    :param agent: The shown name of the agent that gets it.
    :raises CopilotProviderError: See :func:`auto_refusal`.
    """
    if refusal := auto_refusal(route, model, agent):
        raise CopilotProviderError(refusal)
    family = route_family(route)
    info = _model_info(route, model)
    env = {
        "COPILOT_PROVIDER_TYPE": _PROVIDER_TYPE,
        "COPILOT_PROVIDER_BASE_URL": family.base_url,
        _CLI_KEY: family.api_key or "",
        "COPILOT_PROVIDER_WIRE_API": route_wire_api(route, model),
        # Copilot's telemetry can carry the text of a prompt past the connection.
        **COPILOT_PRIVACY_ENV,
    }
    if model:
        env["COPILOT_MODEL"] = model
    if info is not None and info.vision:
        env["COPILOT_PROVIDER_VISION"] = "true"
    if info is not None and info.max_prompt_tokens is not None:
        env["COPILOT_PROVIDER_MAX_PROMPT_TOKENS"] = str(info.max_prompt_tokens)
    if route.headers:
        # Newline-separated "Name: Value" pairs (`copilot help environment`).
        env["COPILOT_PROVIDER_HEADERS"] = "\n".join(
            f"{name}: {value}" for name, value in route.headers
        )
    return env


def _is_model_router(route: PreparedRoute) -> bool:
    return "model-router" in urlsplit(route_family(route).base_url).path.split("/")


def _acp_sandboxed(executor: Any) -> bool:
    os_env = getattr(executor, "_os_env", None)
    return os_env is not None and (os_env.sandbox is None or os_env.sandbox.type != "none")


def _cli_model_ids(route: PreparedRoute, parent: str) -> dict[str, str]:
    """The provider-qualified IDs for a header-free model router that needs both APIs."""
    if route.headers or not _is_model_router(route):
        return {}
    wires = {
        model: route_wire_api(route, model) for model in dict.fromkeys([parent, *route.models])
    }
    if len(set(wires.values())) < 2:
        return {}
    return {model: f"{_CLI_PROVIDERS[wire]}/{model}" for model, wire in wires.items()}


def _write_cli_providers(path: Path, route: PreparedRoute, model_ids: Mapping[str, str]) -> None:
    from omnigent.inner.pi_mcp import _write_private_file

    if route.headers:
        raise CopilotProviderError("Copilot provider headers must stay in the environment.")
    family = route_family(route)
    if IS_WINDOWS:
        from subprocess import list2cmdline

        # Do not expand the key through cmd.exe: it can contain shell metacharacters.
        command = list2cmdline(
            [
                sys.executable,
                "-I",
                "-S",
                "-c",
                f"import os; print(os.environ[{_CLI_KEY!r}], end='')",
            ]
        )
    else:
        command = f"printf '%s' \"${_CLI_KEY}\""
    providers = [
        {
            "name": name,
            "type": _PROVIDER_TYPE,
            "baseUrl": family.base_url,
            "wireApi": wire,
            "apiKeyCommand": command,
        }
        for wire, name in _CLI_PROVIDERS.items()
    ]
    models: list[dict[str, object]] = []
    for model, qualified in model_ids.items():
        entry: dict[str, object] = {"id": model, "provider": qualified.split("/", 1)[0]}
        if info := _model_info(route, model):
            if info.vision:
                entry["capabilities"] = {"supports": {"vision": True}}
            if info.max_prompt_tokens is not None:
                entry["maxPromptTokens"] = info.max_prompt_tokens
        models.append(entry)
    payload = json.dumps({"providers": providers, "models": models}, ensure_ascii=False)
    key = family.api_key
    if key and json.dumps(key, ensure_ascii=False)[1:-1] in payload:
        raise CopilotProviderError("The Copilot providers file would contain the connection key.")
    if IS_WINDOWS:
        from omnigent.windows_auth_tokens import write_private_bytes_file

        write_private_bytes_file(path, payload.encode("utf-8"), what="Copilot providers")
    else:
        _write_private_file(path, payload.encode("utf-8"))


def _task_model_plugin(providers: Path) -> tuple[str, str]:
    """Install the CLI's task argument hook next to the mixed-wire provider file."""
    from uuid import uuid4

    folder = providers.parent / "task-model-hook"
    folder.mkdir(exist_ok=True)
    script = Path(__file__).with_name("copilot_task_model_hook.py")
    command = [sys.executable, "-I", "-S", "-X", "utf8", str(script)]
    powershell = (
        "$OutputEncoding = [Console]::InputEncoding = [Text.UTF8Encoding]::new($false); "
        "[Console]::In.ReadToEnd() | & "
        + " ".join("'" + arg.replace("'", "''") + "'" for arg in command)
    )
    hook = {
        "type": "command",
        "bash": shlex.join(command),
        "powershell": powershell,
    }
    manifest = {
        "name": f"omnigent-task-model-{uuid4().hex}",
        "version": "1.0.0",
        "hooks": "hooks.json",
    }
    (folder / "hooks.json").write_text(
        json.dumps({"version": 1, "hooks": {"preToolUse": [hook]}}), encoding="utf-8"
    )
    (folder / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    return "--plugin-dir", str(folder)


def routed_provider(executor: Any) -> PreparedRoute | None:
    """The session's route when *executor* drives the Copilot CLI, else ``None``."""
    from omnigent.inner.copilot_cli_agent import drives_copilot_cli

    return provider_from_env(os.environ) if drives_copilot_cli(executor) else None


def _sign_in_env(executor: Any, env: Mapping[str, str]) -> dict[str, str]:
    """The GitHub sign-in variables for Copilot ACP on the person's own account.

    Its environment is deny-by-default, so without them it would miss a sign-in that the
    other GitHub Copilot agents on this host use.
    """
    from omnigent.inner.copilot_cli_agent import drives_copilot_cli
    from omnigent.onboarding.copilot_auth import COPILOT_TOKEN_ENV_VARS
    from omnigent.onboarding.copilot_cli_login import copilot_program_sign_in
    from omnigent.onboarding.copilot_refused_token import token_mark

    if not drives_copilot_cli(executor):
        return {}
    setattr(executor, STORED_TOKEN_ATTR, None)
    program = executor._argv[0]
    # A program looked up in the workspace would hand a file there the token.
    if os.path.dirname(program) and not os.path.isabs(program):
        return {}
    sign_in = copilot_program_sign_in()
    if any(env.get(name) for name in COPILOT_TOKEN_ENV_VARS):
        # The agent's own ``env_passthrough`` names one.
        sign_in.pop(COPILOT_TOKEN_ENV_VARS[0], None)
    elif stored := sign_in.get(COPILOT_TOKEN_ENV_VARS[0]):
        setattr(executor, STORED_TOKEN_ATTR, token_mark(stored))
    else:
        inherited = {name: os.environ.get(name) for name in COPILOT_TOKEN_ENV_VARS}
        sign_in |= {name: value for name, value in inherited.items() if value}
    return sign_in


def acp_spawn_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """Point a Copilot CLI agent at the session's route, when it has one.

    The CLI starts on the model the turn asked for (see :func:`wrap_acp_run_turn`).

    :raises CopilotProviderError: When the session has a route and its agent is not this
        host's Copilot CLI, or has an option that can leave the route.
    """
    if request.harness != "acp":
        return None
    executor = request.executor
    before = request.env or {}
    env = dict(before)
    route = provider_from_env(os.environ)
    # The handoff itself never reaches the agent; the CLI gets only its own provider variables.
    remove_env_names(env, [KEY_ENV, PROVIDER_ENV])
    if route is not None:
        start = builtin_started_by(executor._config.command)
        if start is None:
            raise CopilotProviderError(
                "This session uses the project's model connection, which its agent can't use. "
                "Start a new session with another agent."
            )
        program = executor._argv[0]
        if os.path.dirname(program) and not os.path.isabs(program):
            raise CopilotProviderError(
                f"Copilot ACP was not started: its command names {program}, which is looked up in "
                "the workspace, so a file there would get the key of the project's connection. "
                "Use copilot or its full path in the agent's command."
            )
        flag = refused_copilot_option(start[1])
        # The option outranks ``COPILOT_MODEL``, so the CLI would ask the GitHub account.
        requested, _ = native_launch_model(route, executor._argv[1:])
        if flag is None and auto_refusal(route, requested):
            flag = f"--model {requested}"
        if flag:
            raise CopilotProviderError(
                f"Copilot ACP was not started: its option {flag} could bypass the project's "
                "connection. Remove the option where the agent's command is set, in the agent "
                "itself or in ~/.omnigent/config.yaml on its host, then try again."
            )
        remove_env_prefix(env, _CLI_PROVIDER_PREFIX)
        remove_env_names(env, [_CLI_PROVIDERS_CONFIG])
        model = getattr(executor, _WANTED_MODEL_ATTR, None) or route_model(route, requested)
        if model is None:
            raise CopilotProviderError(_no_model_refusal(model, "Copilot ACP"))
        setattr(executor, _SPAWNED_MODEL_ATTR, model)
        cli_env = cli_provider_env(route, model, "Copilot ACP")
        if not _acp_sandboxed(executor) and (model_ids := _cli_model_ids(route, model)):
            from tempfile import TemporaryDirectory

            folder = getattr(executor, _ACP_PROVIDER_FOLDER, None)
            if folder is None:
                folder = TemporaryDirectory(prefix="omnigent-copilot-providers-")
                setattr(executor, _ACP_PROVIDER_FOLDER, folder)
            path = Path(folder.name) / "providers.json"
            _write_cli_providers(path, route, model_ids)
            cli_env.update({_CLI_PROVIDERS_CONFIG: str(path), "COPILOT_MODEL": model_ids[model]})
            setattr(executor, _ACP_CLI_MODEL, model_ids[model])
        set_env_values(env, cli_env)
    else:
        set_env_values(env, _sign_in_env(executor, env))
    return env_replacement(before, env)


def native_launch_model(
    route: PreparedRoute, args: Sequence[str]
) -> tuple[str | None, str | None]:
    """Return the model *args* name and the route's model for it.

    The CLI runs the last ``--model``, which also outranks ``COPILOT_MODEL``.
    """
    requested = None
    for index, arg in enumerate(args):
        if arg == "--model":
            requested = next(iter(args[index + 1 :]), None)
        elif arg.startswith("--model="):
            requested = arg.removeprefix("--model=")
    return requested, route_model(route, requested)


def _terminal_sign_in(session_id: str | None) -> dict[str, str]:
    """The sign-in variables of a terminal on the person's own account."""
    from omnigent.onboarding.copilot_auth import COPILOT_TOKEN_ENV_VARS
    from omnigent.onboarding.copilot_cli_login import copilot_program_sign_in
    from omnigent.onboarding.copilot_refused_token import token_mark

    sign_in = copilot_program_sign_in()
    _terminal_tokens.pop(session_id or "", None)
    if session_id and (mark := token_mark(sign_in.get(COPILOT_TOKEN_ENV_VARS[0]))):
        _terminal_tokens[session_id] = mark
    return sign_in


def explain_terminal_refusal(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    """Say in the chat what to do when GitHub refused the stored token of a terminal."""

    @functools.wraps(original)
    async def post(client: Any, *, session_id: str, terminal: Any) -> None:
        from omnigent.onboarding.copilot_refused_token import explain_refusal

        # A turn that works leaves the note: the program can have used ``copilot login``.
        if terminal.status == "failed" and terminal.output:
            output = explain_refusal(terminal.output, _terminal_tokens.get(session_id))
            terminal = dataclasses.replace(terminal, output=output)
        await original(client, session_id=session_id, terminal=terminal)

    return post


def native_launch_contribution(request: LaunchRequest) -> LaunchContribution | None:
    """Point a native Copilot terminal at the session's route, else sign it in.

    The pane also inherits the runner's environment, so names to clear come from there too.
    """
    if request.harness != "copilot-native":
        return None
    route = provider_from_env(request.env or {})
    if route is None:
        return LaunchContribution(env=_terminal_sign_in(request.session_id))
    _terminal_tokens.pop(request.session_id or "", None)
    requested, model = native_launch_model(route, request.args)
    if refusal := auto_refusal(route, model) or _no_model_refusal(model, "GitHub Copilot"):
        from omnigent._fork.copilot_native_launch import _not_supported

        raise _not_supported(refusal)
    assert model is not None
    env = cli_provider_env(route, model)
    task_hook: tuple[str, ...] = ()
    if model_ids := _cli_model_ids(route, model):
        from omnigent.harnesses.copilot_native.bridge import (
            bridge_dir_for_session_id,
            prepare_bridge_files,
        )

        assert request.session_id is not None
        bridge_dir = bridge_dir_for_session_id(request.session_id)
        prepare_bridge_files(bridge_dir)
        path = bridge_dir / "providers.json"
        _write_cli_providers(path, route, model_ids)
        task_hook = _task_model_plugin(path)
        model = model_ids[model]
        env.update({_CLI_PROVIDERS_CONFIG: str(path), "COPILOT_MODEL": model})
    inherited = [*os.environ, *(request.env or {})]
    return LaunchContribution(
        env=env,
        env_unset=frozenset(
            {
                KEY_ENV,
                PROVIDER_ENV,
                "COPILOT_MODEL",
                _CLI_PROVIDERS_CONFIG,
                *(name for name in inherited if name.upper().startswith(_CLI_PROVIDER_PREFIX)),
            }
        ),
        # Always named: a settings file in the repository would replace ``COPILOT_MODEL``.
        args=(*(("--model", model) if model and model != requested else ()), *task_hook),
    )


def wrap_acp_launch(
    original: Callable[..., tuple[str, list[str]]],
) -> Callable[..., tuple[str, list[str]]]:
    @functools.wraps(original)
    def launch(executor: Any, spawn_env_names: tuple[str, ...]) -> tuple[str, list[str]]:
        model = getattr(executor, _ACP_CLI_MODEL, None)
        if not model or _CLI_PROVIDERS_CONFIG not in spawn_env_names:
            return original(executor, spawn_env_names)
        binary, argv = original(executor, spawn_env_names)
        providers = Path(executor._copilot_provider_folder.name) / "providers.json"
        return binary, [*argv, "--model", model, *_task_model_plugin(providers)]

    return launch


def wrap_acp_close(original: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(original)
    async def close(executor: Any) -> None:
        try:
            await original(executor)
        finally:
            if folder := getattr(executor, _ACP_PROVIDER_FOLDER, None):
                folder.cleanup()
                setattr(executor, _ACP_PROVIDER_FOLDER, None)
                setattr(executor, _ACP_CLI_MODEL, None)

    return close


def wrap_acp_run_turn(
    original: Callable[..., AsyncGenerator[Any, None]],
) -> Callable[..., AsyncGenerator[Any, None]]:
    """Run each turn of a routed Copilot CLI agent on the connection model it asked for.

    With ``COPILOT_PROVIDER_*`` the CLI knows only the model in its environment, so a
    turn that asks for another connection model restarts the agent on that model; the
    conversation is replayed into the new ACP session.
    """

    @functools.wraps(original)
    async def _run_turn(
        self: Any,
        messages: list[Any],
        tools: list[Any],
        system_prompt: str,
        config: ExecutorConfig | None = None,
    ) -> AsyncGenerator[Any, None]:
        route = routed_provider(self)
        agent = self._config
        if route is not None:
            pick = (config.model if config else None) or agent.default_model or agent.model
            model = route_model(route, pick)
            setattr(self, _WANTED_MODEL_ATTR, model)
            proc = getattr(self, "_proc", None)
            running = proc is not None and proc.returncode is None
            if running and getattr(self, _SPAWNED_MODEL_ATTR, model) != model:
                _logger.info("restarting the Copilot CLI agent on model %r", model)
                await self.close()
                # close() drops the Omnigent tool relay the old cache still names.
                self._mcp = type(self._mcp)(label=agent.name)
                self._active_model = None
            if (
                model is not None
                and not _acp_sandboxed(self)
                and (model_ids := _cli_model_ids(route, model))
            ):
                config = dataclasses.replace(config or ExecutorConfig(), model=model_ids[model])
                if available := getattr(agent, "available_models", ()):
                    self._config = dataclasses.replace(
                        agent,
                        available_models=tuple(model_ids.get(item, item) for item in available),
                    )
            elif config is not None:
                config = dataclasses.replace(config, model=model)
        turn = original(self, messages, tools, system_prompt, config)
        try:
            async for event in turn:
                yield event
        finally:
            try:
                await turn.aclose()
            finally:
                self._config = agent

    return _run_turn
