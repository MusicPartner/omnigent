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

import dataclasses
import enum
import importlib
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Literal, get_args, get_origin

import pytest

from omnigent.harness_plugins import harness_capabilities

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
_SIGN_IN = "open: S10, S11, WEB-20 to WEB-22, Settings names `copilot login` for the terminal"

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
    # Open.
    (SDK, "runner.background_titles.service:_BACKGROUND_TITLE_MODELS", _NO_TITLE),
    (TERMINAL, "runner.background_titles.service:_BACKGROUND_TITLE_MODELS", _NO_TITLE),
    (SDK, "runner.app:_TERMINAL_DISPLAY_NAMES", "open: as Codex, a start error says `copilot`"),
    (
        TERMINAL,
        "server.context_breakdown:_SIZED_NATIVE_HISTORY_HARNESSES",
        "open: as Codex, /context does not size the history",
    ),
    (
        TERMINAL,
        "server.project_text_refresh:PUSH_HARNESSES",
        "open: a running session gets a project's new text at its next start",
    ),
    (TERMINAL, "runtime.host_restart:_NOTICE_HARNESSES", "open: no channel for a notice yet"),
    (TERMINAL, "server.message_sender:_NOTICE_HARNESSES", "open: no channel for a notice yet"),
    (TERMINAL, "_fork.unattended:_POPUP_HARNESSES", "open: S32, no question in the terminal"),
    (TERMINAL, "web forkHarness.ts:isNativeHarness", "open: WEB-26, the fork dialog"),
    (SDK, "server.smart_routing:*", _ROUTING),
    (TERMINAL, "server.smart_routing:*", _ROUTING),
    (SDK, "runner.subagent_routing:*", _ROUTING),
    (TERMINAL, "runner.subagent_routing:*", _ROUTING),
    (TERMINAL, "runner.turn_routing:*", _ROUTING),
    (TERMINAL, "web smartRoutingAvailability.ts:*", _ROUTING),
    (TERMINAL, "web CostRoutingControl.tsx:SUBAGENT_ROUTING_HARNESSES", _ROUTING),
    (SDK, "answer credential", _SIGN_IN),
    (TERMINAL, "answer credential", _SIGN_IN),
    (SDK, "answer account", _SIGN_IN),
    (TERMINAL, "answer account", _SIGN_IN),
)
# Rows that another branch closes: they may be gone already. Remove each once it is.
_CLOSING: tuple[tuple[str, str, str], ...] = tuple(
    (form, place, "modes and commands of Copilot: package parity-control")
    for form, place in (
        (TERMINAL, "capability factory_role_mode"),
        (TERMINAL, "factory.role_launch:AUTOMATIC_REVIEW_PERMISSION_MODES"),
        (TERMINAL, "factory.role_launch:PERMISSION_LAUNCH_ARGS"),
        (TERMINAL, "factory.role_launch:_DEFAULT_MODES"),
        (TERMINAL, "native.permission_modes:MANUAL_REVIEW_PERMISSION_MODES"),
        (TERMINAL, "native.permission_modes:PERMISSION_MODE_CONCEPTS"),
        (TERMINAL, "server.scheduled.harness_settings:_INHERITED_MODE_HARNESSES"),
        (TERMINAL, "server.scheduled.harness_settings:_REPORTED_PERMISSION_MODE_LABEL_KEYS"),
        (TERMINAL, "server.routes.sessions.routes_core:_REWIND_HARNESSES"),
        (SDK, "server.routes.sessions.routes_core:_REWIND_HARNESSES"),
        (TERMINAL, "web ChatPage.tsx:LOOP_HARNESSES"),
        (SDK, "web ChatPage.tsx:LOOP_HARNESSES"),
        (TERMINAL, "web nativeHarnessModes.ts:NEW_AUTOMATION_PERMISSION_MODES"),
        (TERMINAL, "web nativeHarnessModes.ts:PERMISSION_MODE_CONCEPTS"),
    )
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
    closing = {(form, place) for form, place, _reason in _CLOSING}
    whole = {(form, place) for form, place in explained if place.endswith(":*")}
    covered = {gap: (gap[0], f"{gap[1].rpartition(':')[0]}:*") for gap in gaps}
    gaps = {covered[gap] if covered[gap] in whole else gap for gap in gaps}

    assert sorted(gaps - explained - closing) == [], "add Copilot there, or a reason to _REASONS"
    assert sorted(explained - gaps) == [], "Copilot is there now: remove these rows of _REASONS"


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
