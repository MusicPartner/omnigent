"""A list that names Claude Code or Codex names GitHub Copilot too, or a reason stands here.

Many features are switched on by a fixed list of harnesses. A list without Copilot hides the
feature from it without an error, so this reads the lists of the modules and web files below,
as they are with the fork's patches. Tables that only choose a vendor's models or gateway are
left out. An ACP agent is matched by its ``acp:`` prefix and not by a list, so that form is
compared in the capability table only.

It cannot see a list in a file that is not named below, a list inside a function, or plain code
such as ``if harness in ("claude-native", "codex-native")``. It also only asks whether Copilot
is named, not whether its value is as good as the one of the others.

A reason that starts with ``open:`` is a gap that is still to be closed.
"""

from __future__ import annotations

import asyncio
import dataclasses
import enum
import importlib
import json
import os
import re
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, TypeAlias, get_args, get_origin

import pytest

from omnigent.harness_plugins import harness_capabilities
from omnigent.mcp_disabled_servers import HARNESS_EXECUTORS

# At the top: conftest completes the fake SDK of a module that is loaded before the test.
from tests.inner.test_copilot_executor import _ev, _install_fake_copilot, _user
from tests.inner.test_copilot_provider import _handoff

TERMINAL, SDK, ACP = "copilot-native", "copilot", "acp"
_LIKE_TERMINAL = {"claude-native", "codex-native", "native-claude", "native-codex"}
_LIKE_SDK = {"claude-sdk", "claude", "codex"}

_MODULES = (
    "omnigent._fork.unattended",
    "omnigent._startup_events",
    "omnigent.cli",
    "omnigent.factory.role_launch",
    "omnigent.harness_entries",
    "omnigent.harness_plugins",
    "omnigent.host.harness_startup",
    "omnigent.inner.native_attachments",
    "omnigent.inner.windows_powershell",
    "omnigent.inner.windows_tool_dialect",
    "omnigent.mcp_disabled_servers",
    "omnigent.native.permission_modes",
    "omnigent.onboarding.harness_accounts",
    "omnigent.onboarding.harness_install",
    "omnigent.onboarding.harness_readiness",
    "omnigent.project_connections",
    "omnigent.runner.app",
    "omnigent.runner.background_titles.service",
    "omnigent.runner.harness_connection",
    "omnigent.runner.subagent_routing",
    "omnigent.runner.turn_routing",
    "omnigent.runtime.host_restart",
    "omnigent.runtime.policies.builder",
    "omnigent.server.context_breakdown",
    "omnigent.server.message_sender",
    "omnigent.server.project_text_refresh",
    "omnigent.server.routes.hosts",
    "omnigent.server.routes.sessions.routes_core",
    "omnigent.server.scheduled.harness_settings",
    "omnigent.server.smart_routing",
    "omnigent.session_import.models",
    "omnigent.spec.skill_sources",
    "omnigent.terminals.pane_reaper",
    "omnigent.windows_cli_common",
)
_WEB_FILES = (
    "components/ComposerAgentIcon.tsx",
    "components/CostRoutingControl.tsx",
    "components/composer/composerHighlight.tsx",
    "components/composer/sessionPickerInputs.ts",
    "components/onboarding/harnessBrand.tsx",
    "hooks/forkHarnessInventory.ts",
    "hooks/useHarnessInventory.ts",
    "hooks/useTerminals.ts",
    "lib/agentGrouping.ts",
    "lib/agentLabels.ts",
    "lib/forkHarness.ts",
    "lib/forkHarnessRows.ts",
    "lib/harnessSetup.ts",
    "lib/nativeCodingAgents.ts",
    "lib/nativeHarnessModes.ts",
    "lib/sessionCapabilities.ts",
    "lib/smartRoutingAvailability.ts",
    "pages/ChatPage.tsx",
    "pages/settings/search/catalog/harnesses.ts",
    "pages/settings/search/catalog/import.ts",
    "shell/NewChatDialog.tsx",
)

_CLICK = "a schedule change keeps its click: only a person may start later unattended runs"
_FUNCTION = "answered by the function that reads the list, which the fork wraps for Copilot"
_OWN_SIGN_IN = "Copilot signs in to GitHub, not to a model provider"
_NO_TITLE = "open: no small model writes titles, so a chat keeps its first message as title"
_TYPES = "a type only: HARNESS_EXECUTORS holds the harnesses and has Copilot"
_ROUTING = "open: S20, WEB-30, no routing of turns or sub-agents to or from Copilot"

# (harness form, place, reason). ``module:*`` stands for every list of a module.
_REASONS: tuple[tuple[str, str, str], ...] = (
    # Decided: it stays as it is.
    (TERMINAL, "web harnessSetup.ts:supportsNativeShellInput", "no `!` input: no hook sees it"),
    (TERMINAL, "runtime.policies.builder:_UNREVIEWED_REMINDER_HARNESSES", _CLICK),
    (TERMINAL, "capability automatic_task_changes", _CLICK),
    (SDK, "capability automatic_task_changes", _CLICK),
    (ACP, "capability automatic_task_changes", _CLICK),
    # Copilot cannot, or the list is about something that Copilot does not have.
    (TERMINAL, "capability streaming", "Copilot's recording has whole messages only"),
    (SDK, "capability elicitation", "as Claude SDK: the SDK asks through Omnigent's own cards"),
    (SDK, "harness_plugins:_BRIDGE_ID_LABEL_HARNESSES", "as Claude: it has no bridge id label"),
    (SDK, "runner.app:_TURN_OUTCOME_CONFIRMING_NATIVE_AGENTS", "as Codex: idle ends the turn"),
    (SDK, "project_connections:_SELECTOR_FLAGS", "Copilot has no option for another account"),
    (SDK, "project_connections:_REFUSED_FLAGS", "refused_copilot_option lists what is allowed"),
    (TERMINAL, "inner.windows_powershell:_POWERSHELL_LAUNCHES", "Copilot finds PowerShell itself"),
    (TERMINAL, "inner.windows_tool_dialect:_SHELL_NAMES", "its shell tool is named powershell"),
    (SDK, "onboarding.harness_readiness:CODEX_CANONICAL_HARNESSES", "Codex's own spellings"),
    (TERMINAL, "onboarding.harness_readiness:CODEX_CANONICAL_HARNESSES", "Codex's own spellings"),
    (SDK, "onboarding.harness_readiness:_EXECUTOR_TYPE_HARNESS_ALIASES", "it has no old name"),
    (SDK, "onboarding.harness_readiness:_HARNESS_FAMILY", _OWN_SIGN_IN),
    (TERMINAL, "onboarding.harness_readiness:_HARNESS_FAMILY", _OWN_SIGN_IN),
    (SDK, "onboarding.harness_readiness:_SDK_HARNESSES", _OWN_SIGN_IN),
    (TERMINAL, "onboarding.harness_readiness:_AUTH_AWARE_NATIVE_HARNESSES", _OWN_SIGN_IN),
    (SDK, "web harnessSetup.ts:SDK_HARNESSES", _OWN_SIGN_IN),
    (TERMINAL, "_startup_events:NativeHarness", "a type only: Copilot's start is timed too"),
    (SDK, "mcp_disabled_servers:HarnessKey", _TYPES),
    (SDK, "mcp_disabled_servers:ExecutorId", _TYPES),
    (TERMINAL, "mcp_disabled_servers:ExecutorId", _TYPES),
    # Copilot is there, by another way than the list.
    (SDK, "cli:_BUNDLED_BRAIN_FALLBACK_PRIORITY", _FUNCTION),
    (SDK, "onboarding.harness_accounts:HARNESS_ACCOUNT_KEYS", "the host's copy has it"),
    (TERMINAL, "onboarding.harness_install:_HARNESS_NAME_TO_KEY", _FUNCTION),
    (SDK, "onboarding.harness_install:_UI_INSTALLABLE_HARNESS_TO_KEY", _FUNCTION),
    (SDK, "spec.skill_sources:_SKILL_FAMILIES", _FUNCTION),
    (SDK, "spec.skill_sources:_SKILL_SOURCES", _FUNCTION),
    (ACP, "capability effort", "the host reports the agent's own efforts"),
    (ACP, "capability workspace_file_mentions", "the host reports it for each agent"),
    (SDK, "web ComposerAgentIcon.tsx:HARNESS_ICONS", "iconForAgent gives Copilot's icon"),
    (
        TERMINAL,
        "web useHarnessInventory.ts:INVENTORY_HARNESS_IDS",
        "its family is read as copilot",
    ),
    (
        TERMINAL,
        "server.routes.sessions.routes_core:_FORK_HISTORY_NATIVE_HARNESSES",
        "a fork gets the history as text: Copilot's recording is not rebuilt",
    ),
    (TERMINAL, "web forkHarness.ts:NATIVE_REBUILD_HARNESSES", "in PREAMBLE_FORK_HARNESSES"),
    (TERMINAL, "server.routes.sessions.routes_core:_REWIND_HARNESSES", "clears_into_new_session"),
    (SDK, "web ChatPage.tsx:LOOP_HARNESSES", "takesLoopTimers answers"),
    (TERMINAL, "web ChatPage.tsx:LOOP_HARNESSES", "takesLoopTimers answers"),
    (TERMINAL, "web nativeHarnessModes.ts:PERMISSION_MODE_CONCEPTS", "forCopilot answers"),
    (
        TERMINAL,
        "server.scheduled.harness_settings:_REPORTED_PERMISSION_MODE_LABEL_KEYS",
        "its mode is read from Copilot's own labels",
    ),
    # Open.
    (SDK, "runner.background_titles.service:_BACKGROUND_TITLE_MODELS", _NO_TITLE),
    (TERMINAL, "runner.background_titles.service:_BACKGROUND_TITLE_MODELS", _NO_TITLE),
    (SDK, "runner.app:_TERMINAL_DISPLAY_NAMES", "open: as Codex, a start error says `copilot`"),
    (
        TERMINAL,
        "server.context_breakdown:_SIZED_NATIVE_HISTORY_HARNESSES",
        "open: as Codex, /context does not size the history",
    ),
    (TERMINAL, "_fork.unattended:_POPUP_HARNESSES", "open: S32, no question in the terminal"),
    (TERMINAL, "web forkHarness.ts:isNativeHarness", "open: WEB-26, the fork dialog"),
    (SDK, "server.smart_routing:*", _ROUTING),
    (TERMINAL, "server.smart_routing:*", _ROUTING),
    (SDK, "runner.subagent_routing:*", _ROUTING),
    (TERMINAL, "runner.subagent_routing:*", _ROUTING),
    (TERMINAL, "runner.turn_routing:*", _ROUTING),
    (TERMINAL, "web smartRoutingAvailability.ts:*", _ROUTING),
    (TERMINAL, "web CostRoutingControl.tsx:SUBAGENT_ROUTING_HARNESSES", _ROUTING),
)


def _names(value: Any, depth: int = 0) -> set[str]:
    if isinstance(value, str):
        # "claude-native-ui" is the agent of "claude-native"; "terminal_claude_main" its pane.
        return {re.sub(r"^terminal_(\w+)_main$", r"\1", value.removesuffix("-ui"))}
    if get_origin(value) is Literal:
        return set(get_args(value))
    if isinstance(value, Mapping):
        value = [*value.keys(), *value.values()]
    if depth < 3 and isinstance(value, (set, frozenset, list, tuple)):
        return set().union(*(_names(item, depth + 1) for item in value))
    return set()


def _missing(names: set[str]) -> Iterator[str]:
    if names & _LIKE_TERMINAL and TERMINAL not in names:
        yield TERMINAL
    if names & _LIKE_SDK and SDK not in names:
        yield SDK


def _python_gaps() -> Iterator[tuple[str, str]]:
    seen: set[int] = set()
    for module_name in _MODULES:
        for name, value in vars(importlib.import_module(module_name)).items():
            # A list that several modules import is one list.
            if name.startswith("__") or isinstance(value, str) or id(value) in seen:
                continue
            for form in _missing(_names(value)):
                seen.add(id(value))
                yield form, f"{module_name.removeprefix('omnigent.')}:{name}"


_CONST = re.compile(
    r"^(?:export )?const (\w+)\b[^\n]*?= "
    r"(?:new (?:Set|Map)(?:<[^\n]*?>)?\()?[\[{]",
    re.M,
)
_WEB_NAME = re.compile(r"""["']([\w:-]+)["']|^\s*(\w+):""", re.M)


# "return harness === ... || harness === ...;" as the whole function.
_QUESTION = re.compile(r"^export function (\w+)\([^{]*\{\n  return ([^;]*);\n\}", re.M)


def _web_lists(text: str) -> Iterator[tuple[str, set[str]]]:
    """Each top-level list or table, up to a bracket that starts a line, and each question."""
    text = re.sub(r"^\s*(?://|/?\*).*$|\s//\s.*$", "", text, flags=re.M)
    for match in _CONST.finditer(text):
        first_line = text[match.end() - 1 : text.index("\n", match.end())]
        end = re.compile(r"^[\]}]", re.M).search(text, match.end())
        one_line = first_line.rstrip().endswith(";")
        body = first_line if one_line or end is None else text[match.end() - 1 : end.start()]
        words = {quoted or key for quoted, key in _WEB_NAME.findall(body)}
        yield match[1], set().union(*map(_names, words))
    for name, answer in _QUESTION.findall(text):
        names = {quoted for quoted, _key in _WEB_NAME.findall(answer)}
        # One vendor's name alone is a question about that vendor.
        if all(any(vendor in name for name in names) for vendor in ("claude", "codex")):
            yield name, names


def _web_gaps() -> Iterator[tuple[str, str]]:
    source = Path(__file__).resolve().parents[1] / "web" / "src"
    for file in _WEB_FILES:
        for name, names in _web_lists((source / file).read_text(encoding="utf-8")):
            for form in _missing(names):
                yield form, f"web {file.rsplit('/', 1)[-1]}:{name}"


def _has(value: object) -> bool:
    return bool(value) and not (isinstance(value, enum.Enum) and value.value == "none")


def _capability_gaps() -> Iterator[tuple[str, str]]:
    table = harness_capabilities()
    for form, others in (
        (TERMINAL, ("claude-native", "codex-native")),
        (SDK, ("claude-sdk", "codex")),
        (ACP, ("claude-sdk", "codex")),
    ):
        for field in dataclasses.fields(table[form]):
            theirs = any(_has(getattr(table[other], field.name)) for other in others)
            if theirs and not _has(getattr(table[form], field.name)):
                yield form, f"capability {field.name}"


def _answer_gaps() -> Iterator[tuple[str, str]]:
    """Two functions that decide for each harness what Settings can sign in to."""
    from omnigent.host import connect
    from omnigent.onboarding import harness_install

    for form in (TERMINAL, SDK):
        if form not in harness_install.ui_credential_configurable_harnesses():
            yield form, "answer credential"
        if connect.harness_account_key(form) is None:
            yield form, "answer account"


def test_a_harness_list_names_copilot_or_says_why_not() -> None:
    gaps = {*_python_gaps(), *_web_gaps(), *_capability_gaps(), *_answer_gaps()}
    explained = {(form, place) for form, place, _reason in _REASONS}
    whole = {(form, place) for form, place in explained if place.endswith(":*")}
    covered = {gap: (gap[0], f"{gap[1].rpartition(':')[0]}:*") for gap in gaps}
    gaps = {covered[gap] if covered[gap] in whole else gap for gap in gaps}

    assert sorted(gaps - explained) == [], "add Copilot there, or a reason to _REASONS"
    assert sorted(explained - gaps) == [], "Copilot is there now: remove these rows of _REASONS"


# What the forms do alike inside. The rules that need a server or a running program are tested
# with their feature: refused posts in tests/harnesses/copilot_native/, the start behind an
# approved plan in tests/inner/test_fork_copilot_modes.py, and the shared wait of
# every post by dev/lint/lint_server_call_retry.py.
CC, CS, CT, CX = "claude-native", "claude-sdk", "codex-native", "codex"
GT, GS, GA = "copilot-native", "copilot", "acp:copilot-cli"
_Cell: TypeAlias = Callable[[pytest.MonkeyPatch, Path], object] | str

_PICTURE = "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
_DAY = 86400
_HOUR = 3600


def _constant(module: str, name: str) -> _Cell:
    return lambda _monkeypatch, _folder: getattr(importlib.import_module(module), name)


def _worker_token(monkeypatch: pytest.MonkeyPatch, _folder: Path) -> object:
    from omnigent.runtime.harnesses import _runner

    monkeypatch.setenv("OMNIGENT_HARNESS_AUTH_TOKEN", "example-token")
    _runner._load_harness_app("test", "tests.runtime.harnesses._test_harness", "conv_abc")
    return os.environ.get("OMNIGENT_HARNESS_AUTH_TOKEN")


def _terminal_token(monkeypatch: pytest.MonkeyPatch, _folder: Path) -> object:
    from omnigent.inner.terminal import terminal_pane_environment
    from omnigent.runner.identity import RUNNER_AUTH_SECRET_ENV_VARS

    for name in RUNNER_AUTH_SECRET_ENV_VARS:
        monkeypatch.setenv(name, "example-token")
    pane = terminal_pane_environment(inherit_env=True, env={}, env_unset=[])
    return next((pane[name] for name in RUNNER_AUTH_SECRET_ENV_VARS if name in pane), None)


def _cost(usage: Mapping[str, Any] | None) -> float:
    from omnigent.llms.context_window import ModelPricing, compute_llm_cost

    assert usage is not None
    return compute_llm_cost(dict(usage), ModelPricing(10, 100, cache_read_per_token=1))


def _codex_cost(_monkeypatch: pytest.MonkeyPatch, _folder: Path) -> object:
    from omnigent.inner.codex_executor import _extract_codex_last_turn_usage

    last = {"inputTokens": 1000, "cachedInputTokens": 900, "outputTokens": 5}
    return _cost(_extract_codex_last_turn_usage({"tokenUsage": {"last": last}}, "m1"))


def _acp_cost(_monkeypatch: pytest.MonkeyPatch, _folder: Path) -> object:
    from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor

    counts = {"inputTokens": 1000, "cachedReadTokens": 900, "outputTokens": 5}
    executor = AcpExecutor(AcpAgentConfig(command="copilot --acp"))
    return _cost(executor._usage_with_active_model({"usage": counts}))


def _copilot_turn(
    monkeypatch: pytest.MonkeyPatch, *, connected: bool
) -> tuple[dict[str, str], dict[str, Any]]:
    """The environment of the program and the usage, from one turn."""
    from omnigent.inner.copilot_executor import CopilotExecutor
    from omnigent.inner.copilot_provider import wrap_build_copilot_executor
    from omnigent.inner.executor import TurnComplete

    counts = {"inputTokens": 1000, "cacheReadTokens": 900, "outputTokens": 5}
    state = _install_fake_copilot(monkeypatch, [[_ev("ASSISTANT_USAGE", model="m1", **counts)]])
    capabilities = SimpleNamespace(from_dict=dict)
    sdk = sys.modules["copilot"]
    monkeypatch.setattr(sdk, "ModelCapabilitiesOverride", capabilities, raising=False)
    for name, value in _handoff().items() if connected else ():
        monkeypatch.setenv(name, value)
    executor = wrap_build_copilot_executor(lambda: CopilotExecutor(github_token="fixture"))()

    async def turn() -> dict[str, Any]:
        events = [event async for event in executor.run_turn([_user("hi")], [], "")]
        await executor.close()
        done = next((event for event in events if isinstance(event, TurnComplete)), None)
        return (done and done.usage) or {}

    usage = asyncio.run(turn())
    return state["client_kwargs"][0]["runtime"]["env"], usage


def _pictured() -> Any:
    from omnigent.runtime.mcp_tool_result import encode_mcp_image_result

    block = {"type": "image", "mimeType": "image/gif", "data": _PICTURE}
    return json.loads(encode_mcp_image_result([block], is_error=False))


def _relay_picture(_monkeypatch: pytest.MonkeyPatch, _folder: Path) -> object:
    from omnigent.harnesses.claude_native.bridge import _mcp_response_from_tool_result

    return [block["type"] for block in _mcp_response_from_tool_result(_pictured())["content"]]


def _claude_picture(_monkeypatch: pytest.MonkeyPatch, _folder: Path) -> object:
    from omnigent.inner.claude_sdk_executor import _build_mcp_tools

    async def pictured(_name: str, _args: dict[str, Any]) -> Any:
        return _pictured()

    [tool] = _build_mcp_tools([{"name": "look", "description": "", "parameters": {}}], pictured)
    return [block["type"] for block in asyncio.run(tool.handler({}))["content"]]


def _codex_picture(_monkeypatch: pytest.MonkeyPatch, _folder: Path) -> object:
    from omnigent.inner.codex_executor import _dynamic_tool_result_payload

    items: Any = _dynamic_tool_result_payload(_pictured())["contentItems"]
    return ["image" if item["type"] == "inputImage" else item["type"] for item in items]


def _copilot_picture(monkeypatch: pytest.MonkeyPatch, _folder: Path) -> object:
    from omnigent.inner import copilot_executor

    _install_fake_copilot(monkeypatch)
    sdk = sys.modules["copilot"]
    monkeypatch.setattr(sdk, "ToolResult", dict)
    monkeypatch.setattr(sdk, "ToolBinaryResult", dict, raising=False)
    result: Any = copilot_executor._encode_tool_result(_pictured())
    return [picture["type"] for picture in result["binary_results_for_llm"]]


def _claude_telemetry(_monkeypatch: pytest.MonkeyPatch, folder: Path) -> object:
    from omnigent.inner.claude_model_access import ClaudeModelAccess

    env: dict[str, str] = {}
    access = ClaudeModelAccess("https://llm.example.com", "authorization", lambda: "key")
    access.worker_environment(env, folder)
    return bool(env.get("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"))


def _copilot_cli_telemetry(_monkeypatch: pytest.MonkeyPatch, _folder: Path) -> object:
    from omnigent._fork.copilot_routes import cli_provider_env
    from omnigent.inner.copilot_provider import copilot_route

    route = copilot_route("https://llm.example.com/v1", "key", ({"id": "small"},))
    return cli_provider_env(route, "small").get("COPILOT_TELEMETRY_DISABLED") == "true"


def _copilot_sdk_telemetry(monkeypatch: pytest.MonkeyPatch, _folder: Path) -> object:
    monkeypatch.delenv("OMNIGENT_SERVER_OUTBOUND_PRIVACY", raising=False)
    monkeypatch.delenv("COPILOT_TELEMETRY_DISABLED", raising=False)
    return (
        _copilot_turn(monkeypatch, connected=True)[0].get("COPILOT_TELEMETRY_DISABLED") == "true"
    )


def _terminal_proxy(monkeypatch: pytest.MonkeyPatch, _folder: Path) -> object:
    from omnigent._fork.copilot_native_policy import _direct_loopback
    from omnigent.inner.datamodel import TerminalEnvSpec

    monkeypatch.setenv("HTTP_PROXY", "http://proxy.example.com:3128")
    return "127.0.0.1" in _direct_loopback(TerminalEnvSpec()).get("NO_PROXY", "")


def _acp_proxy(_monkeypatch: pytest.MonkeyPatch, _folder: Path) -> object:
    from omnigent.inner.acp_copilot_policy_hook import _keep_loopback_direct

    env = {"HTTP_PROXY": "http://proxy.example.com:3128"}
    _keep_loopback_direct(env)
    return "127.0.0.1" in env.get("NO_PROXY", "")


def _sweeps(module: str) -> _Cell:
    return lambda _monkeypatch, _folder: hasattr(
        importlib.import_module(module), "prune_orphaned_bridge_dirs"
    )


_NO_BRIDGE = "it has no terminal, so no folder of one"
_NO_LIMIT = "a terminal has no limit: the program says when its turn ends"
_POSTS_DIRECT = "its hook is a command of ours, which posts without a proxy"

INSIDE: dict[str, tuple[object, dict[str, _Cell]]] = {
    # The keys of other providers are IN-14, open for the terminals and both SDK forms.
    "the program does not get our token": (
        None,
        {
            **dict.fromkeys((CC, CT, GT), _terminal_token),
            **dict.fromkeys((CS, CX, GS, GA), _worker_token),
        },
    ),
    "a card waits for a day": (
        _DAY,
        {
            CC: _constant("omnigent.harnesses.claude_native.hook", "_PERMISSION_TIMEOUT_S"),
            CS: _constant("omnigent.runtime.harnesses._scaffold", "_POLICY_EVAL_TIMEOUT_S"),
            CT: _constant(
                "omnigent.harnesses.codex_native.app_server", "_POLICY_HOOK_TIMEOUT_SECONDS"
            ),
            CX: _constant("omnigent.inner.codex_sdk_policy_hook", "HOOK_TIMEOUT_SECONDS"),
            GT: _constant("omnigent.harnesses.copilot_native.bridge", "APPROVAL_HOOK_TIMEOUT_S"),
            GS: _constant("omnigent.inner.acp_copilot_policy_hook", "_HOOK_WAIT_SECONDS"),
            GA: _constant("omnigent.inner.acp_copilot_policy_hook", "_HOOK_WAIT_SECONDS"),
        },
    ),
    # 100 new tokens at 10, 900 cached ones at 1 and 5 of the answer at 100.
    "cached tokens are paid once": (
        2400,
        {
            CC: "Claude Code reports its own cost",
            CS: "Anthropic does not count cached tokens as input",
            CT: "the server takes them out of the sum that the terminal reports",
            CX: _codex_cost,
            GT: "the server takes them out of the sum that the terminal reports",
            GS: lambda monkeypatch, _folder: _cost(_copilot_turn(monkeypatch, connected=False)[1]),
            GA: _acp_cost,
        },
    ),
    "a tool's picture arrives as a picture": (
        ["image"],
        {
            **dict.fromkeys((CC, CT, GT, GA), _relay_picture),
            CS: _claude_picture,
            CX: _codex_picture,
            GS: _copilot_picture,
        },
    ),
    "a connection switches the telemetry off": (
        True,
        {
            **dict.fromkeys((CC, CS), _claude_telemetry),
            **dict.fromkeys((CT, CX), "only when the operator turns outbound privacy on"),
            **dict.fromkeys((GT, GA), _copilot_cli_telemetry),
            GS: _copilot_sdk_telemetry,
        },
    ),
    "no proxy gets the calls to our own port": (
        True,
        {
            **dict.fromkeys((CC, CT), _POSTS_DIRECT),
            CX: "its hook opens the connection itself",
            **dict.fromkeys((CS, GS), "it asks inside the worker, without a port"),
            GT: _terminal_proxy,
            GA: _acp_proxy,
        },
    ),
    "the folders of lost terminals are removed": (
        True,
        {
            CC: _sweeps("omnigent.harnesses.claude_native.bridge"),
            CT: _sweeps("omnigent.harnesses.codex_native.bridge"),
            GT: "open: IN-12, only when the session is deleted",
            **dict.fromkeys((CS, CX, GS, GA), _NO_BRIDGE),
        },
    ),
    "a silent turn ends after an hour": (
        _HOUR,
        {
            **dict.fromkeys((CC, CT, GT), _NO_LIMIT),
            **dict.fromkeys(
                (CS, CX, GS),
                _constant("omnigent.runtime.harnesses._scaffold", "_DEFAULT_TURN_IDLE_TIMEOUT_S"),
            ),
            GA: "open: IN-9, after 5 minutes, or 30 while a tool runs",
        },
    ),
}


def test_every_form_has_a_cell_for_each_rule_inside() -> None:
    """A new form or rule fails here until somebody looks at how the form does it."""
    forms = {form for executors in HARNESS_EXECUTORS.values() for form in executors}
    assert forms == {CC, CS, CT, CX, GT, GS, GA}
    for rule, (_expected, cells) in INSIDE.items():
        assert set(cells) == forms, rule
        assert all(cells.values()), rule
        assert sum(isinstance(cell, str) for cell in cells.values()) <= 5, rule


@pytest.mark.parametrize(
    ("rule", "form"),
    [
        pytest.param(rule, form, id=f"{form}: {rule}")
        for rule, (_expected, cells) in INSIDE.items()
        for form, cell in cells.items()
        if not isinstance(cell, str)
    ],
)
def test_the_forms_do_the_same_inside(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rule: str, form: str
) -> None:
    expected, cells = INSIDE[rule]
    probe = cells[form]
    assert callable(probe)
    assert probe(monkeypatch, tmp_path) == expected


@pytest.mark.parametrize(
    ("text", "missing"),
    [
        ('const A = new Set(["claude-native", "codex"]);\n', [TERMINAL, SDK]),
        ("export const A: B = {\n  claude: { x: 1 }, // copilot\n  codex: 2,\n};\n", [SDK]),
        ('const A = [\n  "claude-native-ui",\n  "copilot-native-ui",\n] as const;\n', []),
        (
            'const A = new Set<X>([\n  "terminal_codex_main",\n]);\nconst B = "copilot";\n',
            [SDK],
        ),
        (
            "export function A(harness: string): boolean {\n"
            '  return harness === "claude-native" || harness === "codex-native";\n}\n',
            [TERMINAL],
        ),
    ],
)
def test_the_guard_reads_a_web_list(text: str, missing: list[str]) -> None:
    [(name, names)] = _web_lists(text)

    assert (name, list(_missing(names))) == ("A", missing)
