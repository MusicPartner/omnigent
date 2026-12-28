"""Drift guards for the central fork patch registry (omnigent/_fork/)."""

from __future__ import annotations

import ast
import functools
import gc
import importlib
import importlib.util
import inspect
import re
import subprocess
import sys
import types
import warnings
from pathlib import Path
from typing import Any

import pytest

from omnigent._fork import patches
from tests._helpers.fork_manifest import is_fork_module

patches.install()

_ALL = list(patches.PATCHES)
_GUARDED = [patch for patch in _ALL if patch.fingerprint is not None]
_ROOT = Path(__file__).resolve().parents[1]


def _module_source(module_name: str) -> str:
    """Source of *module_name*, found without relying on another test having imported it."""
    spec = importlib.util.find_spec(module_name)
    assert spec is not None and spec.origin, module_name
    return Path(spec.origin).read_text(encoding="utf-8")


def _ids(items: list[patches.Patch]) -> list[str]:
    return [patch.key for patch in items]


@pytest.mark.parametrize("patch", _GUARDED, ids=_ids(_GUARDED))
def test_upstream_fingerprint_matches(patch: patches.Patch) -> None:
    current = patches.fingerprint(patches.original_of(patch))
    by_hand = "the wrapper replaces it: carry the change over by hand, " * patch.replaces
    assert current == patch.fingerprint, (
        f"upstream changed {patch.module}.{patch.attr}; {by_hand}review the wrapper "
        f"({patch.reason}) in its omnigent/_fork topic module and update the "
        f"fingerprint to {current} (dev/fork/print_patch_fingerprints.py)"
    )


# Upstream callables wrapped without a fingerprint on purpose: patch key -> why a change
# upstream cannot break the wrapper unseen.
_UNPINNED = {
    "omnigent.cli:host": (
        "only the group's callback is wrapped and every argument passes through; "
        "a fingerprint would change with each new click option"
    ),
}


def test_every_wrapped_upstream_callable_is_pinned_or_explained() -> None:
    unpinned = set()
    for patch in _ALL:
        if patch.fingerprint is not None or patch.create:
            continue
        original = patches.original_of(patch)
        # Third-party classes and modules a patch swaps out are not upstream's to change.
        module = getattr(original, "__module__", None) or ""
        if callable(original) and module.startswith("omnigent.") and not is_fork_module(module):
            unpinned.add(patch.key)
    assert unpinned == set(_UNPINNED), (
        "give each wrapped upstream function a fingerprint "
        "(dev/fork/print_patch_fingerprints.py), or say in _UNPINNED why it needs none"
    )


# Upstream lists that a patch extends: patch key -> the entries the patch was reviewed against.
_PINNED_LISTS = {
    "omnigent._platform:WINDOWS_ENV_PASSTHROUGH": """
        APPDATA COMSPEC HOMEDRIVE HOMEPATH LOCALAPPDATA NUMBER_OF_PROCESSORS PATHEXT
        PROCESSOR_ARCHITECTURE PROCESSOR_IDENTIFIER PROCESSOR_LEVEL PROCESSOR_REVISION
        PROGRAMDATA SYSTEMDRIVE SYSTEMROOT USERPROFILE WINDIR
    """,
    "omnigent.host.connect:_RUNNER_ENV_ALLOWLIST": """
        AGY_ADC_AUTH AP_CONTEXT_WINDOW_OVERRIDE BROWSER CLAUDE_CODE_ENABLE_TELEMETRY
        CLAUDE_CODE_SKIP_BEDROCK_AUTH CLAUDE_CODE_SUBAGENT_MODEL CLAUDE_CODE_USE_BEDROCK
        CLAUDE_CODE_USE_GATEWAY CLAUDE_CONFIG_DIR CLOUDSDK_ACTIVE_CONFIG_NAME
        CLOUDSDK_CONFIG CODEX_HOME CURL_CA_BUNDLE DATABRICKS_AUTH_STORAGE
        DATABRICKS_CONFIG_FILE DATABRICKS_CONFIG_PROFILE DBUS_SESSION_BUS_ADDRESS
        ENABLE_TOOL_SEARCH GENIE_HOME GH_CONFIG_DIR GITLAB_HOST GIT_SSL_CAINFO
        GIT_SSL_CAPATH GLAB_CONFIG_DIR GLAB_HOST GOOGLE_APPLICATION_CREDENTIALS
        GOOGLE_CLOUD_PROJECT GOOGLE_CLOUD_QUOTA_PROJECT HOME IS_SANDBOX KUBECONFIG LANG
        LOGNAME LOG_TTY_FD_ENV_VAR NODE_EXTRA_CA_CERTS OMNIGENT_ACP_ENV_UNSET
        OMNIGENT_ANTIGRAVITY_REQUIRE_HIDEPID OMNIGENT_AUTH_ENABLED
        OMNIGENT_AUTH_PROVIDER OMNIGENT_BACKGROUND_TITLE_CLAUDE_MODEL
        OMNIGENT_BWRAP_SINGLE_GRANT_RESOLUTION_ENABLED OMNIGENT_CHROME_BROWSER_CDP_URL
        OMNIGENT_CHROME_BROWSER_LOOPBACK_HELD OMNIGENT_CHROME_BROWSER_PROFILE_SETUP
        OMNIGENT_CHROME_BROWSER_STATE_FILE OMNIGENT_CLAUDE_CODE_ENTRYPOINT
        OMNIGENT_CLAUDE_CONFIG_EDIT_GUARD_ENABLED OMNIGENT_CLAUDE_LAUNCHER
        OMNIGENT_CLAUDE_PATH OMNIGENT_CLAUDE_SDK_GATED_SHELL_VIA_OS_TOOL_ENABLED
        OMNIGENT_CLAUDE_SDK_NO_SANDBOX OMNIGENT_CODEX_PATH OMNIGENT_CONFIG_HOME
        OMNIGENT_DATABRICKS_EXTRA_HEADERS OMNIGENT_DATABRICKS_ORG_PIN OMNIGENT_DATA_DIR
        OMNIGENT_DEBUG_LOG_CLIENT_ID OMNIGENT_DEBUG_LOG_CLIENT_SECRET
        OMNIGENT_DEBUG_LOG_CLIENT_SECRET_COMMAND OMNIGENT_DEBUG_LOG_ENDPOINT
        OMNIGENT_DEBUG_LOG_WORKSPACE_URL OMNIGENT_DEFERRED_WAKE_ACTOR
        OMNIGENT_DISABLE_KEYRING OMNIGENT_DOWNLOAD_MASK_CHECK
        OMNIGENT_DOWNLOAD_PATH_OPEN OMNIGENT_FEATURES OMNIGENT_GENIE_PATH
        OMNIGENT_GIT_READS_ALLOW_FETCH OMNIGENT_GIT_READS_VERBOSE_ERRORS
        OMNIGENT_GOOSE_APPROVAL_GUARD OMNIGENT_HARNESS_IDLE_TIMEOUT_S
        OMNIGENT_HARNESS_STDERR_ENABLED OMNIGENT_HOST_SANDBOX_BACKEND
        OMNIGENT_HOST_SLICE_KEY_ENABLED OMNIGENT_LOCAL_SERVER_REUSE_OWNER_CHECK
        OMNIGENT_LOG_LEVEL OMNIGENT_LOG_TO_STDERR OMNIGENT_MCP_AUTH_STATUS_FILE
        OMNIGENT_NATIVE_PANE_IDLE_TIMEOUT_S OMNIGENT_OLLAMA_LISTENER_CHECK
        OMNIGENT_OPENCODE_POLICY_RELAY_ONLY OMNIGENT_PI_ENV_UNSET OMNIGENT_PI_PATH
        OMNIGENT_POLICY_UNAVAILABLE_ACTION OMNIGENT_PRIVATE_HARNESS_HOME
        OMNIGENT_PROXY_BEARER_FILE OMNIGENT_PROXY_BEARER_SERVER_URL
        OMNIGENT_RUNNER_ENV_PASSTHROUGH OMNIGENT_RUNNER_HUMAN_WAIT_HOLD_S
        OMNIGENT_SYS_TERMINAL_ALLOW_RUNNER_TERMINALS OMNIGENT_TELEMETRY_ENABLED
        OMNIGENT_TERMINAL_IDLE_POLL_BACKOFF OMNIGENT_UNCONTAINED_GIT_READ_HARDENING
        OMNIGENT_WRAPPER_COMMAND PATH PYTHONPATH PYTHONUTF8 PYTHON_KEYRING_BACKEND
        REQUESTS_CA_BUNDLE SHELL SSH_AUTH_SOCK SSL_CERT_DIR SSL_CERT_FILE TEMP TERM
        TERMINFO TERMINFO_DIRS TMP TMPDIR TUNNEL_AUTH_RETRY_BASE_ENV_VAR TZ USER
        WINDOWS_ENV_PASSTHROUGH XDG_CONFIG_DIRS XDG_CONFIG_HOME XDG_RUNTIME_DIR
    """,
    "omnigent.host.frames:HOST_CAPABILITIES": """
        CAP_ACP_AGENTS CAP_CHROME_BROWSER_CONFIG CAP_CHROME_COPY_ALL_SIGN_INS
        CAP_CHROME_COPY_SIGN_INS
        CAP_CHROME_MANUAL_SIGN_IN CAP_CHROME_PROFILE_SETUP
        CAP_CHROME_PROFILE_SETUP_CONFIG CAP_CHROME_PROFILE_SETUP_FLOW
        CAP_CLONE_REPOSITORY CAP_CODEX_PLAN_AT_LAUNCH CAP_CODEX_SIDE_CHAT
        CAP_CODEX_SIDE_CHAT_RESUME CAP_FILESYSTEM_ATTACHMENTS
        CAP_FILESYSTEM_ATTACHMENT_DELIVERY CAP_HARNESS_ACCOUNTS CAP_HARNESS_LOGIN
        CAP_HARNESS_REPORT CAP_HARNESS_STARTUP CAP_IMPORT_SKIP_KNOWN
        CAP_LONG_SESSION_MESSAGES CAP_MCP_INVENTORY CAP_MCP_REGISTRY
        CAP_MCP_SERVER_ENABLED CAP_MCP_TOOLS CAP_MEMORY_IMPORT_SKILL
        CAP_ORCHESTRATOR_SKILL CAP_PLUGINS CAP_REFRESH_HARNESSES CAP_SESSION_SKILLS
        CAP_SKILL_CONTENT CAP_TCP_EGRESS CAP_WORKFLOWS CAP_WORKSPACE_API
        CAP_WORKTREE_CREATE_BUDGET
    """,
}


def _listed_entries(source: str, name: str) -> set[str]:
    """What *source* puts in its module list *name*: string literals and constants, by name.

    Read from the source, not the value: that one is patched, and differs by platform.
    """
    values: list[ast.AST] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign) and node.value:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id == name for target in targets):
                values.append(node.value)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id == name:
                values += node.args
    entries: set[str] = set()
    for child in (child for value in values for child in ast.walk(value)):
        match child:
            case ast.Constant(value=str(entry)):
                entries.add(entry)
            case ast.Name(id=entry) | ast.Attribute(attr=entry) if entry.isupper():
                entries.add(entry)
    return entries


def _list_drift(source: str, name: str, pinned: str) -> str:
    """What upstream added to or removed from a pinned list; empty when nothing changed."""
    now, before = _listed_entries(source, name), set(pinned.split())
    drift = {"added": sorted(now - before), "removed": sorted(before - now)}
    return "; ".join(f"{verb} {', '.join(names)}" for verb, names in drift.items() if names)


@pytest.mark.parametrize("key", _PINNED_LISTS)
def test_an_upstream_list_that_a_patch_extends_is_unchanged(key: str) -> None:
    module, _, name = key.partition(":")
    reasons = [patch.reason for patch in _ALL if patch.key == key]
    assert reasons, f"no patch extends {key} any more: drop its pin"
    drift = _list_drift(_module_source(module), name, _PINNED_LISTS[key])
    assert not drift, (
        f"upstream changed {key}: {drift}. Review what the fork adds ({'; '.join(reasons)}) "
        "in its omnigent/_fork topic module, then update _PINNED_LISTS"
    )


def test_list_drift_names_what_upstream_added_and_removed() -> None:
    source = (
        "NAMES: list[str] = [other.KEPT, 'plain']\n"
        "if sys.platform == 'darwin':\n    NAMES.append(ONLY_MAC)\n"
        "NAMES += ['later']\nOTHER = ['elsewhere']\n"
    )
    assert _list_drift(source, "NAMES", "KEPT plain ONLY_MAC later") == ""
    assert _list_drift(source, "NAMES", "KEPT plain gone") == "added ONLY_MAC, later; removed gone"


def _installed(patch: patches.Patch) -> Any:
    owner: Any = importlib.import_module(patch.module)
    *parents, name = patch.attr.split(".")
    for part in parents:
        owner = getattr(owner, part)
    current = vars(owner)[name]
    current = current.fget if isinstance(current, property) else current
    return getattr(current, "__func__", current)


def _can_reach(wrapper: Any, original: Any) -> bool:
    """Whether *wrapper* holds *original* where its code can call it.

    ``functools.wraps`` and the registry only note the original on the wrapper's attributes,
    so a function counts by its closure and defaults, and a class by its bases.
    """
    pending, seen = [wrapper], {}
    while pending:
        held = pending.pop()
        if held is original:
            return True
        if id(held) in seen or isinstance(held, types.ModuleType):
            continue
        seen[id(held)] = held
        if isinstance(held, types.FunctionType):
            pending += [*(held.__closure__ or ()), held.__defaults__, held.__kwdefaults__]
        elif isinstance(held, type):
            pending += held.__bases__
        else:
            pending += gc.get_referents(held)
    return False


def test_a_wrapper_that_never_calls_its_target_is_marked() -> None:
    """One that only bypasses it on Windows still holds it, and is marked by review alone."""
    marked = {patch.key for patch in _GUARDED if patch.replaces}
    unmarked = [
        patch.key
        for patch in _GUARDED
        if patch.key not in marked
        and not _can_reach(_installed(patch), patches.original_of(patch))
    ]
    assert not unmarked, (
        f"{unmarked} never call upstream's code: decorate the factory with "
        "patches.replaces_upstream, so that whoever updates the fingerprint is told"
    )


def _refused_arguments(wrapper: Any, original: Any) -> list[str]:
    """Parameters of *original* that a call to *wrapper* could not pass."""
    parameter = inspect.Parameter
    positional = (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD)
    taken = inspect.signature(wrapper, follow_wrapped=False).parameters
    kinds = [taken_parameter.kind for taken_parameter in taken.values()]
    slots = sum(kind in positional for kind in kinds)
    refused = []
    for index, (name, wanted) in enumerate(inspect.signature(original).parameters.items()):
        by_place = wanted.kind in positional and (
            index < slots or parameter.VAR_POSITIONAL in kinds
        )
        variadic = wanted.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD)
        if not (variadic or by_place or name in taken or parameter.VAR_KEYWORD in kinds):
            refused.append(name)
    return refused


def test_wrappers_take_every_argument_upstream_takes() -> None:
    """A parameter upstream adds raises ``TypeError`` in a wrapper that lists its own."""
    refused = {}
    for patch in _GUARDED:
        original = patches.original_of(patch)
        if not inspect.isfunction(original):
            continue
        wrapper = patch.factory(original, importlib.import_module(patch.module))
        if inspect.isfunction(wrapper) and (names := _refused_arguments(wrapper, original)):
            refused[patch.layer_key] = names
    assert not refused, "take these arguments, or forward *args and **kwargs"


def test_reaching_the_original_is_not_a_mention_of_it() -> None:
    def original() -> None: ...

    class Holder:
        def __init__(self, held: Any) -> None:
            self.held = held

        def call(self) -> None:
            self.held()

    calls = functools.wraps(original)(lambda: original())
    replaces = functools.wraps(original)(lambda: None)
    assert _can_reach(calls, original)
    assert _can_reach(functools.partial(calls), original)
    assert _can_reach(Holder(original).call, original)
    assert _can_reach(functools.lru_cache(calls), original)
    assert not _can_reach(replaces, original)
    assert not _can_reach(functools.partial(replaces), original)


@pytest.mark.parametrize("patch", _ALL, ids=_ids(_ALL))
def test_patch_is_installed(patch: patches.Patch) -> None:
    current = _installed(patch)
    if patch.fingerprint is not None:
        assert hasattr(current, patches._ORIGINAL_ATTR), f"{patch.key} is not wrapped"
    assert any(key == patch.layer_key for key, _ in patches._APPLIED)


@pytest.mark.parametrize("patch", _GUARDED, ids=_ids(_GUARDED))
def test_no_second_rebinding_in_upstream_file(patch: patches.Patch) -> None:
    source = _module_source(patch.module)
    pattern = rf"^{re.escape(patch.attr)}\s*=[^=]"
    assert not re.search(pattern, source, re.MULTILINE), (
        f"{patch.module} rebinds {patch.attr} itself; the registry is the only seam"
    )
    if "." not in patch.attr:
        # A contextmanager or injection-lock wrapper unwraps to its source, so the
        # fingerprint pins it; an overload is a typing stub, not a decorator on the
        # implementation.
        unwrapped = (
            r"(contextlib\.)?contextmanager|(typing\.)?overload|_serialize_bridge_injection"
        )
        decorator = rf"@(?!({unwrapped})\n)\w+(\.\w+)*"
        decorated = rf"^{decorator}\n(async )?def {re.escape(patch.attr)}\("
        assert not re.search(decorated, source, re.MULTILINE)


def test_loading_the_patches_loads_no_third_party_library_or_asyncio() -> None:
    """Every hook and CLI start imports the package, and with it every patch module."""
    code = (
        "import sys; before = set(sys.modules); import omnigent; "
        "names = {name.partition('.')[0] for name in set(sys.modules) - before}; "
        "print(*sorted(names - sys.stdlib_module_names - {'omnigent'} | names & {'asyncio'}))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    assert result.stdout.split() == [], "import these inside the function that needs them"


def test_a_runners_session_start_loads_no_database_or_server_code() -> None:
    """Of the server, a runner loads only the names of the feature flags."""
    code = (
        "import sys; "
        "from omnigent.runtime import get_caps, set_remote_routing_available; "
        "get_caps(); set_remote_routing_available(True); "
        "heavy = ('sqlalchemy', 'omnigent.db', 'omnigent.server'); "
        "print(*sorted(m for m in sys.modules if any(m == h or m.startswith(h + '.') "
        "for h in heavy)))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    assert result.stdout.split() == ["omnigent.server", "omnigent.server.feature_flags"]


def test_install_is_idempotent() -> None:
    before = list(sys.meta_path)
    patches.install()
    assert sys.meta_path == before


def test_apply_to_is_idempotent_on_the_patched_module() -> None:
    module = importlib.import_module("omnigent.update_check")
    wrapped = module._pip_invocation
    patches.apply_to(module)
    assert module._pip_invocation is wrapped


def test_property_patch_wraps_the_getter_and_keeps_the_setter() -> None:
    module = types.ModuleType("omnigent_fork_property_probe")

    class Probe:
        def __init__(self) -> None:
            self._value = "upstream"

        @property
        def value(self) -> str:
            """Upstream docstring."""
            return self._value

        @value.setter
        def value(self, new: str) -> None:
            self._value = new

    module.Probe = Probe  # type: ignore[attr-defined]

    def factory(original: Any, owner_module: Any) -> Any:
        @functools.wraps(original)
        def value(self: Probe) -> str:
            return original(self) + "+fork"

        return value

    patch = patches.Patch(module.__name__, "Probe.value", factory, None, "test")
    patches._apply_one(patch, module)
    probe = Probe()
    assert probe.value == "upstream+fork"
    probe.value = "changed"
    assert probe.value == "changed+fork"
    assert Probe.value.__doc__ == "Upstream docstring."
    assert getattr(Probe.value.fget, patches._ORIGINAL_ATTR).__name__ == "value"


def test_property_patch_keeps_the_upstream_docstring_without_wraps() -> None:
    module = types.ModuleType("omnigent_fork_property_doc_probe")

    class Probe:
        @property
        def value(self) -> str:
            """Upstream docstring."""
            return "upstream"

    module.Probe = Probe  # type: ignore[attr-defined]

    def factory(original: Any, owner_module: Any) -> Any:
        def value(self: Probe) -> str:
            return original(self) + "+fork"

        return value

    patches._apply_one(
        patches.Patch(module.__name__, "Probe.value", factory, None, "test"), module
    )
    assert Probe().value == "upstream+fork"
    assert Probe.value.__doc__ == "Upstream docstring."


def test_missing_attribute_fails_loudly() -> None:
    patch = patches.Patch("omnigent._fork", "no_such_name", lambda o, m: o, "x", "test")
    with pytest.raises(RuntimeError, match="no_such_name"):
        patches._apply_one(patch, importlib.import_module("omnigent._fork"))


_IMPORTERS = (
    "omnigent.inner.pi_executor",
    "omnigent.inner.terminal",
    "omnigent.inner.claude_sdk_executor",
    "omnigent.terminals.backend",
    "omnigent.terminals.registry",
    "omnigent.runner.native.orchestration",
    "omnigent.harnesses.codex_native.main",
    "omnigent.spec.codex_plugin_skills",
    "omnigent.host.maintenance",
    "omnigent.models.model_catalog",
)


def test_no_import_time_capture_of_an_unpatched_original() -> None:
    """A module that did ``from target import name`` must hold the wrapper, not the original."""
    for name in _IMPORTERS:
        importlib.import_module(name)
    stale: list[str] = []
    for patch in _GUARDED:
        original = patches.original_of(patch)
        # Names the target merely re-exports keep their pre-existing per-module behaviour.
        if "." in patch.attr or getattr(original, "__module__", None) != patch.module:
            continue
        for module_name, module in list(sys.modules.items()):
            if module_name.startswith("omnigent.") and vars(module).get(patch.attr) is original:
                stale.append(f"{module_name}.{patch.attr}")
    assert not stale, f"captured the unpatched original: {stale}"


def _fresh_module(name: str = "fork_guard_probe") -> types.ModuleType:
    return types.ModuleType(name)


def test_create_injections_never_clash_with_upstream() -> None:
    """A create=True name that upstream now defines must be reviewed and dropped."""
    assert not patches.PRE_EXISTING, (
        f"upstream now defines {sorted(patches.PRE_EXISTING)}; drop these injections "
        "from their omnigent/_fork topic module"
    )


def test_create_over_an_equal_existing_value_is_silent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(patches, "PRE_EXISTING", set())
    module = _fresh_module()
    module.flag = True  # type: ignore[attr-defined]
    patch = patches.Patch(module.__name__, "flag", lambda o, m: True, None, "test", create=True)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        patches._apply_one(patch, module)
    assert module.flag is True  # type: ignore[attr-defined]


def test_create_over_a_different_value_warns_and_applies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(patches, "PRE_EXISTING", set())
    module = _fresh_module()
    module.flag = "upstream"  # type: ignore[attr-defined]
    patch = patches.Patch(module.__name__, "flag", lambda o, m: "fork", None, "test", create=True)
    with pytest.warns(RuntimeWarning, match="upstream now defines"):
        patches._apply_one(patch, module)
    assert module.flag == "fork"  # type: ignore[attr-defined]
    assert patches.PRE_EXISTING == {patch.key}  # noqa: SIM300


def test_reload_does_not_flag_a_name_the_patch_created(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    name = "fork_reload_probe"
    (tmp_path / f"{name}.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(tmp_path)
    patch = patches.Patch(name, "flag", lambda o, m: object(), None, "test", create=True)
    monkeypatch.setattr(patches, "PATCHES", [patch])
    monkeypatch.setattr(patches._finder, "_targets", frozenset({name}))
    monkeypatch.setattr(patches, "PRE_EXISTING", set())
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        module = importlib.import_module(name)
        first = module.flag
        importlib.reload(module)
    assert set() == patches.PRE_EXISTING
    assert module.flag is not first
    del sys.modules[name]


def test_register_rejects_a_conflicting_duplicate_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(patches, "PATCHES", [])

    def first(original: object, module: object) -> object:
        return original

    def second(original: object, module: object) -> object:
        return module

    kept = patches.register(patches.Patch("m", "a", first, None, "one"))
    assert patches.register(patches.Patch("m", "a", first, None, "one")) is kept
    with pytest.raises(ValueError, match="conflicting"):
        patches.register(patches.Patch("m", "a", second, None, "two"))
    assert patches.PATCHES == [kept]  # noqa: SIM300


@pytest.mark.parametrize("order", [(0, 1, 2), (2, 0, 1), (1, 2, 0)])
def test_layers_of_one_name_wrap_in_layer_order(
    monkeypatch: pytest.MonkeyPatch, order: tuple[int, ...]
) -> None:
    """Two features may wrap one name; neither the load order nor a removed layer matters."""
    monkeypatch.setattr(patches, "PATCHES", [])
    module = _fresh_module()

    def name() -> str:
        return "upstream"

    module.name = name  # type: ignore[attr-defined]

    def layer(number: int) -> patches.Patch:
        def factory(original: Any, _module: Any) -> Any:
            return functools.wraps(original)(lambda: f"{number}({original()})")

        return patches.Patch(module.__name__, "name", factory, None, "probe", layer=number)

    patches.register(patches.Patch(module.__name__, "before", lambda o, _: o, None, "probe"))
    registered = {number: patches.register(layer(number)) for number in order}
    patches.register(patches.Patch(module.__name__, "after", lambda o, _: o, None, "probe"))
    assert [(p.attr, p.layer) for p in patches.PATCHES] == [
        ("before", 0),
        ("name", 0),
        ("name", 1),
        ("name", 2),
        ("after", 0),
    ]
    with pytest.raises(ValueError, match="conflicting"):
        patches.register(
            patches.Patch(module.__name__, "name", lambda o, _: o, None, "x", layer=1)
        )

    monkeypatch.setattr(patches, "PATCHES", [registered[0], registered[2]])
    patches.apply_to(module)
    patches.apply_to(module)
    assert module.name() == "2(0(upstream))"
    assert getattr(module.name, patches._ORIGINAL_ATTR) is name


def _referenced_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            names.add(child.id)
        elif isinstance(child, ast.Attribute):
            names.add(child.attr)
    return names


def _main_path_nodes(tree: ast.Module) -> list[ast.AST]:
    nodes: list[ast.AST] = []
    for node in tree.body:
        is_main = isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == "main"
        is_guard = isinstance(node, ast.If) and "__main__" in ast.dump(node.test)
        if is_main or is_guard:
            nodes.append(node)
    return nodes


def _names_reachable_from_main(tree: ast.Module) -> set[str]:
    """Names referenced by ``main`` or the ``__main__`` guard, through module-level definitions."""
    definitions = {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
    }
    pending = _main_path_nodes(tree)
    visited: set[str] = set()
    reached: set[str] = set()
    while pending:
        for name in _referenced_names(pending.pop()):
            reached.add(name)
            if name in definitions and name not in visited:
                visited.add(name)
                pending.append(definitions[name])
    return reached


def test_modules_run_with_dash_m_do_not_use_patched_names_in_main() -> None:
    """``python -m`` runs a module as ``__main__``, which the import hook never patches."""
    by_module: dict[str, set[str]] = {}
    for patch in _ALL:
        by_module.setdefault(patch.module, set()).add(patch.attr.split(".")[0])
    offenders: list[str] = []
    for module_name, patched in by_module.items():
        source = _module_source(module_name)
        if "apply_main(" in source:
            continue
        used = _names_reachable_from_main(ast.parse(source)) & patched
        offenders.extend(f"{module_name}: {name}" for name in sorted(used))
    assert not offenders, (
        f"main() of a module run with python -m uses patched names {offenders}; call "
        "patches.apply_main in that module or keep the name out of the main path"
    )


@pytest.mark.parametrize(
    ("module_name", "attr"),
    [
        ("omnigent.harnesses.claude_native.status", "_write_record_atomic"),
        ("omnigent.harnesses.claude_native.bridge", "_write_private_file"),
        ("omnigent.harnesses.codex_native.hook", "hook_payload_to_evaluation_request"),
    ],
)
def test_module_run_with_dash_m_is_patched(module_name: str, attr: str) -> None:
    """The module's own globals are wrapped when it runs as ``__main__``."""
    # runpy._run_module_as_main is what ``python -m`` runs; --help stops main early.
    script = (
        "import runpy, sys\n"
        "sys.argv = ['probe', '--help']\n"
        "try:\n"
        f"    runpy._run_module_as_main({module_name!r}, alter_argv=False)\n"
        "except SystemExit:\n"
        "    pass\n"
        f"print(hasattr(sys.modules['__main__'].{attr}, {patches._ORIGINAL_ATTR!r}))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
        cwd=_ROOT,
    )
    assert result.stdout.strip().splitlines()[-1] == "True", result.stderr


def _count_calls(module_name: str, pattern: str) -> int:
    source = _module_source(module_name)
    return len(re.findall(pattern, source))


@pytest.mark.parametrize(
    ("module_name", "pattern", "expected", "proxy"),
    [
        (
            "omnigent.terminals.ws_common",
            r'asyncio\.create_subprocess_exec\(\s*"tmux"',
            0,
            "asyncio",
        ),
        ("omnigent.native.native_cost_popup", r"shlex\.join\(", 2, "shlex"),
        ("omnigent.inner.os_env", r"shutil\.which\(", 2, "shutil"),
        ("omnigent.inner.acp_executor", r"shlex\.\w+\(", 2, "shlex"),
        ("omnigent.inner.claude_model_access", r"os\.O_NOFOLLOW", 1, "os"),
        ("omnigent.harnesses.claude_native.diagnostics", r"dir_fd=", 5, "os"),
        ("omnigent.harnesses.claude_native.diagnostics", r"os\.close\(", 11, "os"),
        (
            "omnigent.harnesses.codex_native.app_server",
            r"policy_allow_cache\.\w+\(",
            1,
            "policy_allow_cache",
        ),
        ("omnigent.models.model_catalog", r"default_shell_argv\(", 1, "default_shell_argv"),
    ],
)
def test_module_proxy_call_sites_are_pinned(
    module_name: str, pattern: str, expected: int, proxy: str
) -> None:
    found = _count_calls(module_name, pattern)
    assert found == expected, (
        f"{module_name} now has {found} call sites matching {pattern!r} (expected {expected}); "
        f"review the {proxy} proxy in omnigent/_fork before updating the count"
    )


def test_spaces_stays_off_unless_an_operator_names_it() -> None:
    """Windows refuses spaces at start (`_fork/windows_host_cli.py`), so they stay opt-in."""
    from omnigent.server.feature_flags import Feature, resolve_feature_flags

    assert not resolve_feature_flags({}).enabled(Feature.SPACES), (
        "upstream now turns spaces on by default: every Windows server would refuse to start"
    )
