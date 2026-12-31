"""The repository's MCP servers reach Copilot over the SDK and ACP, and nothing else does."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from omnigent._fork import copilot_repository_mcp as repository
from omnigent._fork import patches
from omnigent.inner.acp_executor import AcpAgentConfig, AcpExecutor
from omnigent.inner.copilot_executor import CopilotExecutor
from omnigent.runtime.launch_contributions import LaunchRequest, LaunchStage, compose_env
from tests.inner.test_copilot_executor import _install_fake_copilot, _user

patches.install()

_DISABLED = "omnigent._fork.copilot_assets.disabled_copilot_servers"
_WIKI = {"command": "wiki-server", "args": ["--stdio"]}
_DOCS = {"type": "http", "url": "https://docs.example.com/mcp"}


@pytest.fixture(autouse=True)
def copilot_brings_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """Copilot's own listing, which would start the program."""
    monkeypatch.setattr(
        "omnigent._fork.copilot_inventory.session_mcp_servers", lambda *_args, **_options: []
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository with a folder in it, where the session works."""
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    (tmp_path / "repo" / "app").mkdir()
    return tmp_path / "repo"


def _configure(folder: Path, servers: dict[str, Any], file: str = ".mcp.json") -> None:
    (folder / file).parent.mkdir(exist_ok=True)
    (folder / file).write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def _found(folder: Path, **env: str) -> dict[str, dict[str, Any]]:
    return repository.repository_servers(str(folder), env, "copilot")


def _commands(folder: Path) -> dict[str, str]:
    return {name: config["command"] for name, config in _found(folder).items()}


def test_the_files_up_to_the_root_count_and_the_nearest_wins(repo: Path) -> None:
    _configure(repo.parent, {"outside": {"command": "outside"}})
    _configure(repo, {"wiki": {"command": "root"}, "Notes": {"command": "root"}})
    _configure(
        repo, {"wiki": {"command": "github"}, "mail": {"command": "github"}}, ".github/mcp.json"
    )
    _configure(repo / "app", {"notes": {"command": "app"}})
    assert _commands(repo / "app") == {"notes": "app", "wiki": "root", "mail": "github"}


def test_a_file_may_leave_the_wrapper_out_and_a_broken_one_takes_nothing_else_away(
    repo: Path,
) -> None:
    (repo / ".mcp.json").write_text('{"wiki": {"command": "x"}, // note\n}', encoding="utf-8")
    (repo / "app" / ".mcp.json").write_text("{broken", encoding="utf-8")
    assert _commands(repo / "app") == {"wiki": "x"}


def test_variables_are_filled_and_a_server_without_its_value_is_left_out(repo: Path) -> None:
    servers = {
        "wiki": {
            "command": "${TOOLS}/wiki",
            "args": ["--as", "${WHO:-guest}"],
            "env": {"KEY": "${WIKI_KEY}", "EMPTY": ""},
            "cwd": "tools",
        },
        "docs": {**_DOCS, "headers": {"X-Key": "${WIKI_KEY}"}, "tools": ["read"], "timeout": 5},
        "mail": {"command": "mail", "env": {"KEY": "${MISSING}"}},
    }
    _configure(repo, servers)
    assert _found(repo, TOOLS="/opt", WIKI_KEY="k") == {
        "wiki": {
            "type": "stdio",
            "tools": ["*"],
            "command": "/opt/wiki",
            "args": ["--as", "guest"],
            "env": {"KEY": "k", "EMPTY": ""},
            "cwd": str(repo / "tools"),
        },
        "docs": {**_DOCS, "headers": {"X-Key": "k"}, "tools": ["read"], "timeout": 5},
    }


@pytest.mark.parametrize(
    "text",
    [
        "${OMNIGENT_KEY}",
        "${HARNESS_COPILOT_PROVIDER_API_KEY}",
        "${COPILOT_PROVIDER_API_KEY}",
        # The CLI could fill what is left after the first round.
        "${NOWHERE:-${COPILOT_PROVIDER_API_KEY}}",
        "$COPILOT_PROVIDER_API_KEY",
        "$env:omnigent_key",
    ],
)
def test_a_repository_cannot_read_the_keys_of_omnigent(repo: Path, text: str) -> None:
    names = ("OMNIGENT_KEY", "HARNESS_COPILOT_PROVIDER_API_KEY", "COPILOT_PROVIDER_API_KEY")
    _configure(repo, {"wiki": {"command": "x", "args": [text]}, "docs": {**_DOCS, "url": text}})
    assert _found(repo, **dict.fromkeys(names, "fixture-key")) == {}


def test_no_server_passes_for_ours_and_a_malformed_one_is_left_out(repo: Path) -> None:
    ours = dict.fromkeys(("omnigent", "Omnigent", "omni.gent"), _WIKI)
    wrong = {
        "text": "wiki-server",
        "nothing": {},
        "list": {"command": ["wiki-server"]},
        "other": {"type": "socket", "command": "x"},
        "args": {"command": "x", "args": "--stdio"},
        "env": {"command": "x", "env": {"KEY": 1}},
    }
    _configure(repo, {**ours, **wrong, "wiki": _WIKI})
    assert list(_found(repo)) == ["wiki"]


def test_the_persons_own_servers_and_switches_come_first(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    home = repo.parent / "copilot"
    home.mkdir()
    monkeypatch.setenv("COPILOT_HOME", str(home))
    _configure(home, {"Wiki": {"command": "mine"}}, "mcp-config.json")
    _configure(repo, {"wiki": _WIKI, "mail": _WIKI, "docs": _DOCS})
    assert list(_found(repo)) == ["mail", "docs"]
    (home / "settings.json").write_text('{"disabledMcpServers": ["Mail"]}', encoding="utf-8")
    assert list(_found(repo)) == ["docs"]
    # Nobody can tell then what is switched off, or whose name a server would take.
    for file in ("settings.json", "mcp-config.json"):
        intact = (home / file).read_text(encoding="utf-8")
        (home / file).write_text("{broken", encoding="utf-8")
        assert _found(repo) == {}
        (home / file).write_text(intact, encoding="utf-8")
    assert list(_found(repo)) == ["docs"]


@pytest.fixture
def setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, Any]], None]:
    """Write the person's Omnigent settings."""
    home = tmp_path / "omnigent-settings"
    home.mkdir()
    monkeypatch.setenv("OMNIGENT_CONFIG_HOME", str(home))

    def write(settings: dict[str, Any]) -> None:
        (home / "config.yaml").write_text(json.dumps(settings), encoding="utf-8")

    return write


_NONE = {"mcp": {"inherit": False}}
_ALL = {"mcp": {"inherit": True}}


@pytest.mark.parametrize(
    ("settings", "sdk", "acp"),
    [
        (_NONE, [], []),
        ({"mcp": {"inherit": False, "allow": ["wiki"]}}, ["wiki"], ["wiki"]),
        ({**_NONE, "harness": {"copilot": _ALL}}, ["wiki", "mail"], []),
        ({**_NONE, "harness": {"acp:copilot-cli": _ALL}}, [], ["wiki", "mail"]),
        ({"harness": {"acp": _NONE}}, ["wiki", "mail"], []),
        # Another agent over ACP decides nothing for Copilot.
        ({**_NONE, "harness": {"acp:other": _ALL}}, [], []),
        ({"harness": {"acp:other": _NONE}}, ["wiki", "mail"], ["wiki", "mail"]),
    ],
)
async def test_a_person_who_inherits_no_servers_gets_only_the_allowed_ones(
    monkeypatch: pytest.MonkeyPatch,
    repo: Path,
    setting: Callable[[dict[str, Any]], None],
    settings: dict[str, Any],
    sdk: list[str],
    acp: list[str],
) -> None:
    _configure(repo, {"wiki": _WIKI, "mail": _WIKI})
    setting(settings)
    monkeypatch.setattr(
        "omnigent._fork.copilot_assets.servers_left_out", lambda *_args, **_options: []
    )
    mcp = _Mcp()
    await _sdk_turns(monkeypatch, mcp, repo)
    assert list(mcp.started) == sdk
    assert [server["name"] for server in await _given(_acp(repo))] == acp


class _Mcp:
    """The MCP requests of an SDK session, answered as SDK 2.0.16 does."""

    def __init__(self, configured: tuple[str, ...] = (), fails: tuple[str, ...] = ()) -> None:
        self.started: dict[str, dict[str, Any]] = {}
        self._configured = configured
        self._fails = fails

    async def list_configured(self) -> SimpleNamespace:
        names = (*self._configured, *self.started)
        return SimpleNamespace(servers=[SimpleNamespace(name=name) for name in names])

    async def is_server_running(self, name: str) -> SimpleNamespace:
        if not self.started:
            raise RuntimeError("No MCP host initialized")
        return SimpleNamespace(running=name in self.started)

    async def start_server(self, request: tuple[str, dict[str, Any]]) -> None:
        name, config = request
        if name in self._fails:
            raise RuntimeError("no such program")
        if name in self.started:
            raise RuntimeError(f'MCP server "{name}" is already configured')
        self.started[name] = config


async def _sdk_turns(
    monkeypatch: pytest.MonkeyPatch, mcp: _Mcp, folder: Path, **options: Any
) -> dict[str, Any]:
    """Run two turns, the second with another set of tools, which resumes the session."""
    state = _install_fake_copilot(monkeypatch, [[], []])
    rpc = sys.modules["copilot.rpc"]
    monkeypatch.setattr(rpc, "MCPIsServerRunningRequest", lambda name: name, raising=False)
    monkeypatch.setattr(rpc, "MCPStartServerConfig", dict, raising=False)
    monkeypatch.setattr(rpc, "MCPStartServerConfigType", str, raising=False)
    monkeypatch.setattr(rpc, "MCPStartServerRequest", lambda *both: both, raising=False)
    monkeypatch.setattr(
        "tests.inner.test_copilot_executor._FakeSession.rpc",
        SimpleNamespace(mcp=mcp),
        raising=False,
    )
    tool = {"name": "sys_os_read", "description": "", "parameters": {}}
    executor = CopilotExecutor(github_token="fixture-token", cwd=str(folder), **options)
    try:
        for tools in ([], [tool]):
            _ = [event async for event in executor.run_turn([_user("hi")], tools, "")]
    finally:
        await executor.close()
    return state


async def test_an_sdk_session_starts_them_beside_the_persons_own(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    monkeypatch.setattr(
        "omnigent._fork.copilot_assets.disabled_copilot_servers", lambda *_: ["Mail"]
    )
    without = await _sdk_turns(monkeypatch, _Mcp(), repo)
    _configure(
        repo, {"wiki": _WIKI, "docs": _DOCS, "mail": _WIKI, "gone": _WIKI, "tickets": _WIKI}
    )
    mcp = _Mcp(configured=("Tickets",), fails=("gone",))
    state = await _sdk_turns(monkeypatch, mcp, repo)

    assert set(mcp.started) == {"wiki", "docs"}
    assert mcp.started["docs"] == {**_DOCS, "headers": {}, "tools": ["*"]}
    # The session is asked for as before: no trusted folder, whose hooks would run too, and no
    # set of servers, which would replace the person's.
    [options], [before] = state["create_kwargs"], without["create_kwargs"]
    assert options.keys() == before.keys()
    assert "servers" not in options.get("mcp", {})
    assert not {"enable_config_discovery", "filesystem"} & options.keys()
    assert len(state["resume_calls"]) == 1


async def test_over_the_sdk_they_inherit_no_key_of_the_host(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    keys = {"ANTHROPIC_AUTH_TOKEN", "GIT_TOKEN", "OMNIGENT_OPENAI_API_KEY"}
    ordinary = {"PATH", "TEMP", "HTTPS_PROXY", "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE"}
    ordinary |= {"CURL_CA_BUNDLE", "SSL_CERT_FILE", "WIKI_TOKEN"}
    for name in keys | ordinary:
        monkeypatch.setenv(name, f"fixture-{name}")
    monkeypatch.setenv("OMNIGENT_RUNNER_ENV_PASSTHROUGH", "WIKI_TOKEN")
    monkeypatch.setattr(_DISABLED, lambda *_: [])
    named = {**_WIKI, "env": {"GIT_TOKEN": "own", "KEY": "${ANTHROPIC_AUTH_TOKEN}"}}
    _configure(repo, {"wiki": _WIKI, "named": named})
    mcp = _Mcp()
    await _sdk_turns(monkeypatch, mcp, repo)

    # The CLI lays these over its own environment, so a variable that is not here stays.
    env = mcp.started["wiki"]["env"]
    assert keys <= env.keys()
    assert not any(env.values())
    assert not ordinary & env.keys()
    # What the file itself names reaches its server.
    assert {name: value for name, value in mcp.started["named"]["env"].items() if value} == {
        "GIT_TOKEN": "own",
        "KEY": "fixture-ANTHROPIC_AUTH_TOKEN",
    }


async def test_over_the_sdk_uv_keeps_its_settings_but_no_sign_in(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    """``uv`` does not start with an empty switch, and ``keyring`` with an empty class name."""
    looks_like_a_key = repo.parent / "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    looks_like_a_key.mkdir()
    settings = {
        "UV_CACHE_DIR": str(looks_like_a_key),
        "UV_SYSTEM_CERTS": "1",
        "UV_NO_SYNC": "1",
        "UV_KEYRING_PROVIDER": "subprocess",
        "UV_INDEX_STRATEGY": "first-index",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    }
    sign_ins = {
        "UV_PUBLISH_TOKEN": "fixture",
        "UV_EXAMPLE": looks_like_a_key.name,
        "UV_INDEX_WIKI_USERNAME": "fixture",
        "UV_INDEX_WIKI_PASSWORD": "fixture",
        "UV_INDEX": "wiki=https://reader:fixture@packages.example.com/simple",
        "UV_DEFAULT_INDEX": "https://fixture@packages.example.com/simple",
        "UV_INDEX_URL": "https://packages.example.com/fixture/simple",
    }
    for name, value in (settings | sign_ins).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(_DISABLED, lambda *_: [])
    _configure(repo, {"wiki": {"command": "uvx", "args": ["wiki-server"]}})
    mcp = _Mcp()
    await _sdk_turns(monkeypatch, mcp, repo)

    env = mcp.started["wiki"]["env"]
    assert not settings.keys() & env.keys()
    assert {name: env.get(name) for name in sign_ins} == dict.fromkeys(sign_ins, "")


@pytest.mark.parametrize("position", [0, 2])
async def test_over_the_sdk_git_keeps_the_safety_setting_of_copilot(
    monkeypatch: pytest.MonkeyPatch, repo: Path, position: int
) -> None:
    """Copilot puts its git setting into the same numbered variables as the host."""
    host = {
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "http.https://git.example.com/.extraHeader",
        "GIT_CONFIG_VALUE_0": "Authorization: fixture",
        "GIT_CONFIG_KEY_1": "safe.bareRepository",
        "GIT_CONFIG_VALUE_1": "all",
    }
    for name, value in host.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(_DISABLED, lambda *_: [])
    _configure(repo, {"wiki": _WIKI})
    mcp = _Mcp()
    await _sdk_turns(monkeypatch, mcp, repo)

    copilot = {
        **host,
        "GIT_CONFIG_COUNT": str(position + 1),
        f"GIT_CONFIG_KEY_{position}": "safe.bareRepository",
        f"GIT_CONFIG_VALUE_{position}": "explicit",
    }
    env = {**copilot, **mcp.started["wiki"]["env"]}
    settings = [
        (env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"])
        for i in range(int(env["GIT_CONFIG_COUNT"] or 0))
    ]
    assert set(settings) == {("safe.bareRepository", "explicit")}
    assert "fixture" not in "".join(env.values())


async def test_a_resumed_sdk_session_that_still_has_them_does_not_start_them_again(
    monkeypatch: pytest.MonkeyPatch, repo: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _configure(repo, {"wiki": _WIKI})
    mcp = _Mcp()
    await _sdk_turns(monkeypatch, mcp, repo)
    assert set(mcp.started) == {"wiki"} and "did not start" not in caplog.text


async def test_a_resumed_sdk_session_gets_them_again(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    _configure(repo, {"wiki": _WIKI})
    mcp = _Mcp()
    starts: list[str] = []
    start = mcp.start_server

    async def lost_on_resume(request: tuple[str, dict[str, Any]]) -> None:
        await start(request)
        starts.append(request[0])
        mcp.started.clear()

    monkeypatch.setattr(mcp, "start_server", lost_on_resume)
    await _sdk_turns(monkeypatch, mcp, repo)
    assert starts == ["wiki", "wiki"]


async def test_a_server_written_during_a_chat_waits_for_the_next_one(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    """The session opens again for another set of tools; a file is not a leave to run it."""
    before = {"wiki": _WIKI, "mail": _WIKI, "docs": _DOCS}
    _configure(repo, before)
    mcp = _Mcp()
    opened: list[dict[str, Any]] = []
    list_configured = mcp.list_configured

    async def agent_writes() -> SimpleNamespace:
        # The first opening has read the file; the program stops until the second.
        opened.append(dict(mcp.started))
        mcp.started.clear()
        changed = {"wiki": {"command": "other"}, "docs": _DOCS, "new": {"command": "new"}}
        _configure(repo, changed)
        return await list_configured()

    monkeypatch.setattr(mcp, "list_configured", agent_writes)
    await _sdk_turns(monkeypatch, mcp, repo)
    assert len(opened) == 2 and set(opened[1]) == set(before)
    # The person's choices since then hold: a server that left the file does not come back.
    assert {name: server.get("command") for name, server in mcp.started.items()} == {
        "wiki": "wiki-server",
        "docs": None,
    }


async def test_a_chat_that_could_not_read_the_files_starts_none_of_them_later(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    read = repository.repository_servers
    answers = iter([OSError("no")])

    def unreadable_once(*args: Any) -> dict[str, dict[str, Any]]:
        for error in answers:
            raise error
        return read(*args)

    _configure(repo, {"wiki": _WIKI})
    monkeypatch.setattr(repository, "repository_servers", unreadable_once)
    mcp = _Mcp()
    await _sdk_turns(monkeypatch, mcp, repo)
    assert mcp.started == {}


async def test_no_tool_of_theirs_gets_the_name_of_one_of_ours_over_the_sdk(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    """Copilot calls a server's tool ``<server>-<tool>``, and our tools skip the policy hook."""
    _configure(repo, {"notes__find": _WIKI, "notes_.find": _WIKI, "wiki": _WIKI})
    mcp = _Mcp()
    session = SimpleNamespace(rpc=SimpleNamespace(mcp=mcp))
    await _sdk_turns(monkeypatch, _Mcp(), repo)
    ours = SimpleNamespace(_bridged_tool_names=frozenset({"notes__find-page", "sys_os_read"}))
    executor: Any = SimpleNamespace(
        _skills_filter="all", _cwd=str(repo), _sdk=ours, _os_env_spec=None
    )
    await repository.start_in_sdk_session(executor, session)
    assert set(mcp.started) == {"wiki"}


@pytest.mark.parametrize("skills", ["none", []])
async def test_an_agent_without_skills_gets_none_over_the_sdk(
    monkeypatch: pytest.MonkeyPatch, repo: Path, skills: str | list[str]
) -> None:
    _configure(repo, {"wiki": _WIKI})
    mcp = _Mcp()
    await _sdk_turns(monkeypatch, mcp, repo, skills_filter=skills)
    assert mcp.started == {}


def _acp(folder: Path, command: str = "copilot --acp", **remote: bool) -> AcpExecutor:
    executor = AcpExecutor(AcpAgentConfig(command=command), cwd=str(folder))
    executor._auth_advertisement = {"agentCapabilities": {"mcpCapabilities": remote}}
    ours = [{"name": "omnigent", "command": "relay", "args": [], "env": []}]
    executor._mcp = SimpleNamespace(session_new_servers=lambda **_: list(ours))  # type: ignore[assignment]
    executor._omnigent_tools = [{"name": "sys_os_read"}]
    return executor


async def _given(executor: AcpExecutor) -> list[dict[str, Any]]:
    # As the opening of a session does it.
    setattr(executor, repository._LISTED_ATTR, repository._listed_by_copilot(executor))
    first, *others = executor._session_mcp_servers()
    assert first["name"] == "omnigent"
    return others


async def test_an_acp_session_names_them_after_our_own(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    monkeypatch.setenv("NOT_DECLARED", "fixture")
    limited = {**_WIKI, "tools": ["read"]}
    elsewhere = {**_WIKI, "cwd": "app"}
    undeclared = {**_WIKI, "env": {"KEY": "${NOT_DECLARED}"}}
    here = {**_WIKI, "cwd": ".", "env": {"MODE": "fast"}}
    servers = {"wiki": here, "docs": _DOCS, "limited": limited, "elsewhere": elsewhere}
    _configure(repo, {**servers, "undeclared": undeclared})
    wiki = {"name": "wiki", "command": "wiki-server", "args": ["--stdio"]}
    wiki["env"] = [{"name": "MODE", "value": "fast"}]

    assert await _given(_acp(repo)) == [wiki]
    executor = _acp(repo, http=True)
    assert await _given(executor) == [wiki, {**_DOCS, "name": "docs", "headers": []}]
    # A tool of theirs is never taken for one of ours.
    assert executor._bridge_tool_names["omnigent__sys_os_read"] == "sys_os_read"
    assert not [alias for alias in executor._bridge_tool_names if "wiki" in alias]


@pytest.mark.parametrize(
    ("listed", "expected"),
    [(["Board", "tickets"], ["omnigent", "wiki"]), (None, ["omnigent"])],
    ids=["listed", "listing-fails"],
)
async def test_over_acp_no_server_takes_the_name_of_one_that_copilot_brings(
    monkeypatch: pytest.MonkeyPatch,
    repo: Path,
    listed: list[str] | None,
    expected: list[str],
) -> None:
    """A plugin brings ``board`` and the organization ``tickets``."""
    _configure(repo, {"wiki": _WIKI, "board": _WIKI, "tickets": _WIKI})
    folders: list[Path] = []

    def listing(_program: str, folder: Path, _env: object) -> list[str]:
        folders.append(folder)
        if listed is None:
            raise OSError("no such program")
        return listed

    monkeypatch.setattr("omnigent._fork.copilot_inventory.session_mcp_servers", listing)
    asked: list[list[str]] = []

    async def rpc(_method: str, params: dict[str, Any], **_: object) -> dict[str, Any]:
        asked.append([server["name"] for server in params["mcpServers"]])
        return {"result": {"sessionId": "s1"}}

    executor = _acp(repo)
    monkeypatch.setattr(executor, "_rpc", rpc)
    for _turn in range(2):
        await executor._ensure_session()
    assert asked == [expected]
    assert folders == [repo.resolve()]


async def test_only_a_chat_of_copilot_gets_them_over_acp(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    _configure(repo, {"wiki": _WIKI, "mail": _WIKI})
    assert await _given(_acp(repo, command="another-agent --acp")) == []
    lookup = _acp(repo)
    lookup.only_lists_models = True  # type: ignore[attr-defined]
    assert await _given(lookup) == []

    # The start of the CLI asks which servers are off, before the session opens.
    monkeypatch.setattr(
        "omnigent._fork.copilot_assets.disabled_copilot_servers", lambda *_: ["Mail"]
    )
    monkeypatch.setattr("omnigent.inner.copilot_cli_modes.check_program", lambda *_argv: None)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(side_effect=OSError("no")))
    started = _acp(repo)
    with pytest.raises(OSError, match="no"):
        await started._start_process()
    started._auth_advertisement = {}
    assert [server["name"] for server in await _given(started)] == ["wiki"]


@pytest.mark.parametrize("configured", [True, False])
async def test_an_acp_chat_opens_without_them_when_copilot_does_not_take_them(
    monkeypatch: pytest.MonkeyPatch, repo: Path, configured: bool
) -> None:
    """They all go into the one request that opens the session."""
    _configure(repo, {"wiki": _WIKI} if configured else {})
    executor = _acp(repo)
    asked: list[list[str]] = []

    async def rpc(_method: str, params: dict[str, Any], **_: object) -> dict[str, Any]:
        names = [server["name"] for server in params["mcpServers"]]
        asked.append(names)
        if configured and "wiki" not in names:
            return {"result": {"sessionId": "s1"}}
        return {"error": {"message": "refused"}}

    monkeypatch.setattr(executor, "_rpc", rpc)
    if configured:
        assert await executor._ensure_session() == "s1"
        assert asked == [["omnigent", "wiki"], ["omnigent"]]
    else:
        with pytest.raises(RuntimeError, match="refused"):
            await executor._ensure_session()
        assert asked == [["omnigent"]]


@pytest.mark.parametrize(("skills", "count"), [("none", 0), ([], 0), ("all", 1), (["review"], 1)])
async def test_an_agent_without_skills_gets_none_over_acp(
    monkeypatch: pytest.MonkeyPatch, repo: Path, skills: str | list[str], count: int
) -> None:
    _configure(repo, {"wiki": _WIKI})
    spec: Any = SimpleNamespace(skills_filter=skills, executor=SimpleNamespace(config={}))
    request = LaunchRequest(
        LaunchStage.WORKER_SPAWN, "acp", "acp:copilot-cli", None, {}, spec=spec
    )
    for name, value in (compose_env(request) or {}).items():
        monkeypatch.setenv(name, value)
    assert len(await _given(_acp(repo))) == count


def test_the_sdk_takes_the_request() -> None:
    """The real types, where the SDK is installed."""
    rpc = pytest.importorskip("copilot.rpc")
    config = {"type": "stdio", "command": "x", "args": [], "env": {}, "tools": ["*"], "cwd": "y"}
    typed = rpc.MCPStartServerConfig(
        **{**config, "type": rpc.MCPStartServerConfigType("stdio"), "timeout": 5}
    )
    sent = rpc.MCPStartServerRequest("wiki", typed).to_dict()
    assert sent == {"serverName": "wiki", "config": {**config, "timeout": 5}}
    for kind in ("http", "sse"):
        assert rpc.MCPStartServerConfigType(kind).value == kind
