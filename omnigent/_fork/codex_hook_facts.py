"""The tool check of a Codex terminal asks the policy, whatever the bridge folder says.

Upstream's hook reads the session, the relay and the server from the bridge folder, and Codex
reads the hook's registration and trust from its home in that folder, again for each new thread.
The shell runs as the same person and can write there. For a session with a server:

* The registration and its trust are launch arguments of Codex. They stay in its memory, for
  every thread; its own files cannot remove, disable or change them.
* The hook asks the process that started Codex, which knows the session, the relay and the
  server from its own work. Its address is part of the hook's command. No answer refuses the
  call. The files still give the keys: a wrong one gets no verdict, so it refuses too.
* The ``.env`` in Codex's home, which sets variables for Codex and its hooks, is deleted before
  each start.
* Codex stops a call whose hook failed (``onFailure: block``), but a program can end the hook with
  exit code 0, and that looks like no objection. So the hook tells the process that started Codex
  which call it lets run. When Codex reports the end of a hook for any other call, that process
  ends Codex and the turn fails. Codex may have started the command a moment before, and it
  reports only the threads that this process follows.
* A hook can change a call after the policy allowed it. Of the hooks in files, only Omnigent's and
  those that the person trusted in their own Codex run in a terminal from the web, and the chat
  says how many are off. At their own terminal, the person reviews them.

So, apart from the points below, no file in the bridge folder makes a tool run without the
policy's verdict. That says nothing about what an allowed call then does. The shell runs as the
same person, Codex's trust of hooks notices none of the following, and it can still:

* Add its own hook to Codex's files, with a trust hash that it counts itself, also as if the
  person had trusted it. New threads load the hook, and it can change a call after the policy
  allowed it. Nothing found prevents that: Codex takes "managed hooks only" from no launch
  argument, the hook that ends last decides the input, and the hook list shows the files of
  now, not the hooks that a thread has loaded.
* Change the start files of the person's shell, and so what an allowed command does. zsh reads
  ``~/.zshenv`` for the hook as well, and can end it there.
* Change what else Codex and the hook read in Codex's home: the model that the policy is told,
  the names that count as Omnigent's own tools, and programs that Codex starts by itself, such
  as MCP servers and ``notify``.
* Write ``.env`` again between its deletion and Codex's start. It cannot name another address,
  but can set a proxy or a library for the hook.
* Set "managed hooks only" in the machine's ``requirements.toml``, which any user of Windows
  can create unless an administrator made its folder. New threads then drop this check.
* See the address, as other users of a Linux or macOS machine can, and with it the session and
  the server, but no key. Once the process that started Codex is gone, another program can take
  its port and answer.
* Change these processes, say at the address that a call may run, talk to Codex's own socket,
  start another Codex, or change program files. Codex before 0.173 runs a call whose hook failed.

A Codex that does not take the check is not started; the session says why.

A finished tool is judged the same way, because a policy can count results and stop later calls
by them. Prompts keep upstream's hook in ``hooks.json``: without ``state.json`` nobody judges them.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import io
import json
import logging
import os
import secrets
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from threading import Lock, Thread
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote
from weakref import WeakValueDictionary

from omnigent._fork import launch_notes
from omnigent._fork.patches import Patch, register
from omnigent.windows_paths import same_entry

if TYPE_CHECKING:
    from email.message import Message
    from io import BufferedIOBase

_logger = logging.getLogger(__name__)

_FLAG = "--ask-launcher"
# The events that are judged, by the name Codex gives them in a trust key.
_EVENTS = {"PreToolUse": "pre_tool_use", "PostToolUse": "post_tool_use"}
_OURS = (*(f"hooks.{event}=" for event in _EVENTS), "hooks.state=")

# The relays of this process by bridge folder; the runner owns them.
_relays: WeakValueDictionary[str, Any] = WeakValueDictionary()
# The sessions of this process by the secret last part of the address their hook asks.
_sessions: dict[str, _Session] = {}
# What Codex itself counted for a trust key and command where it differs from our count.
_counted: dict[tuple[str, str], str] = {}
_listener: list[str] = []
_listener_lock = Lock()


def _key(folder: Path) -> str:
    return os.path.normcase(os.path.abspath(folder))


def _let_run() -> Any:
    from omnigent.inner.codex_sdk_policy_hook import LetRun

    return LetRun()


@dataclass
class _Session:
    """What the hook of one Codex may believe."""

    folder: Path
    session_id: str
    server_url: str
    server: Any
    # The calls that the hook let run.
    let_run: Any = field(default_factory=_let_run)

    def relay(self) -> dict[str, Any] | None:
        """The address, key and session of the running relay, never from its file."""
        relay = _relays.get(_key(self.folder))
        if relay is None or relay._closed.is_set() or not relay._relay_info.get("session_id"):
            return None
        return dict(relay._relay_info)

    def facts(self) -> dict[str, Any]:
        info = self.relay()
        known = (info["url"], info["session_id"]) if info else None
        return {"session_id": self.session_id, "server_url": self.server_url, "relay": known}

    def judge(self, headers: Message, body: BufferedIOBase) -> tuple[int, bytes]:  # noqa: ARG002
        """Answer a posted event with a status and a body; Codex posts none."""
        return 404, b""


class _Answer(BaseHTTPRequestHandler):
    # For a request that announces more than it sends; not for the answer of a judge.
    timeout = 10

    def do_GET(self) -> None:
        secret, _, call = self.path.strip("/").partition("/")
        session = _sessions.get(secret)
        if session is None:
            self.send_error(404)
            return
        if call:
            session.let_run.add(unquote(call))
        self._send(200, json.dumps(session.facts()).encode())

    def do_POST(self) -> None:
        session = _sessions.get(self.path.strip("/"))
        self._send(*(session.judge(self.headers, self.rfile) if session else (404, b"")))

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        """Keep the secret address out of the log."""


def _address(session: _Session) -> str:
    """Answer for *session* from now on, instead of an earlier Codex of its folder."""
    folder = _key(session.folder)
    # The folder's next Codex gets the same address: the trust hash counts the whole command.
    known = (s for s, earlier in list(_sessions.items()) if _key(earlier.folder) == folder)
    return _answer_for(session, next(known, None) or secrets.token_urlsafe(32))


def _answer_for(session: _Session, secret: str) -> str:
    """Answer for *session* at the address that ends in *secret*, and return the address."""
    from omnigent.harnesses.claude_native.bridge import _start_bridge_http_server

    with _listener_lock:
        if not _listener:
            httpd, url = _start_bridge_http_server(_Answer)
            Thread(target=httpd.serve_forever, name="hook-facts", daemon=True).start()
            _listener.append(url)
        _sessions.pop(secret, None)
        _sessions[secret] = session
    return f"{_listener[0]}/{secret}"


def _toml(value: object) -> str:
    # ``<`` and ``>`` would redirect where a Codex wrapper is a Windows batch file.
    text = json.dumps(value, ensure_ascii=False)
    return text.replace("<", "\\u003c").replace(">", "\\u003e")


def _trust_hash(event: str, hook: dict[str, Any]) -> str:
    """Codex's hash of one hook without a matcher."""
    identity = {"event_name": event, "hooks": [{"async": False, **hook}]}
    text = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"sha256:{hashlib.sha256(text.encode()).hexdigest()}"


def _arguments(hooks: dict[str, dict[str, Any]]) -> tuple[str, ...]:
    """The ``-c`` values that register and trust each event's hook."""
    root = "C:\\<session-flags>\\" if os.name == "nt" else "/<session-flags>/"
    registered, trusted = [], []
    for event, hook in hooks.items():
        fields = ",".join(f"{name}={_toml(value)}" for name, value in hook.items())
        registered.append(f"hooks.{event}=[{{hooks=[{{{fields}}}]}}]")
        key = f"{root}config.toml:{_EVENTS[event]}:0:0"
        trust = _counted.get((key, hook["command"])) or _trust_hash(_EVENTS[event], hook)
        trusted.append(f"{_toml(key)}={{enabled=true,trusted_hash={_toml(trust)}}}")
    return (*registered, f"hooks.state={{{','.join(trusted)}}}")


def _move_the_check(server: Any, module: Any, address: str) -> None:
    """Take the check out of ``hooks.json`` and give it to Codex as launch arguments."""
    settings = module._codex_policy_hooks_settings(server.bridge_dir, server.python_executable)
    path = server.codex_home / "hooks.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    hooks = {}
    for event in _EVENTS:
        [ours] = settings["hooks"][event]
        check, *others = ours["hooks"]
        groups = (
            {**group, "hooks": others} if group == ours else group
            for group in document["hooks"].get(event, [])
        )
        document["hooks"][event] = [group for group in groups if group.get("hooks")]
        # Without the shell guard of Linux and macOS, which believes a time in the folder.
        command = check["command"].rpartition("\n{ ")[2].removesuffix("; }")
        hooks[event] = {**check, "command": f"{command} {_FLAG}={address}"}
    module.write_codex_hooks_file(server.codex_home, [document])
    server._app_server_feature_overrides = (
        *(o for o in server._app_server_feature_overrides if not o.startswith(_OURS)),
        *_arguments(hooks),
    )


async def _refuse_an_old_command(server: Any, module: Any) -> None:
    """Judge the configured command by its own version: upstream asks the Codex on ``PATH``."""
    from packaging.version import Version

    from omnigent.errors import ErrorCode, OmnigentError
    from omnigent.onboarding.fork_harness_minimums import CODEX_MIN_VERSION
    from omnigent.onboarding.fork_harness_state import outdated_sentence
    from omnigent.onboarding.provider_config import OPENAI_FAMILY

    found = await module._codex_cli_version(*server.app_server_command)
    version = ".".join(map(str, found)) if found else None
    if version is None or Version(version) < Version(CODEX_MIN_VERSION):
        sentence = outdated_sentence(OPENAI_FAMILY, server.app_server_command[0], version)
        # The chat keeps the first 256 characters, so what to do comes first.
        raise OmnigentError(
            "Codex was not started. The command `harness.codex-native.app_server` in config.yaml "
            f"must answer `--version` as Codex does. {sentence}",
            code=ErrorCode.HARNESS_NOT_CONFIGURED,
        )


def _start_with_the_check(
    original: Callable[..., Awaitable[None]], module: Any
) -> Callable[..., Awaitable[None]]:
    @functools.wraps(original)
    async def _spawn_app_server_process(self: Any, resolved_listen: str) -> None:
        if self.policy_hook_registered and self.ap_server_url and self.session_id:
            if self.app_server_command:
                await _refuse_an_old_command(self, module)
            session = _Session(self.bridge_dir, self.session_id, self.ap_server_url, self)
            _move_the_check(self, module, _address(session))
            dotenv = self.codex_home / ".env"
            if dotenv.is_file() or dotenv.is_symlink():
                dotenv.unlink()
        await original(self, resolved_listen)

    return _spawn_app_server_process


def _own_commands(server: Any, module: Any) -> set[str]:
    """The commands that Omnigent itself wrote into the session's ``hooks.json``."""
    python = server.python_executable
    payloads = [module._codex_policy_hooks_settings(server.bridge_dir, python, turn_routing=True)]
    if folder := module.codex_router_bridge_dir(server.env):
        router = module.codex_router_hooks_settings(
            folder,
            session_id=module.codex_router_session_id(server.env),
            harness="codex-native",
            python_executable=python,
        )
        payloads.append(router)
    groups = (
        group for payload in payloads for event in payload["hooks"].values() for group in event
    )
    return {hook["command"] for group in groups for hook in group["hooks"]}


def _trusted_by_the_person(module: Any) -> dict[str, tuple[str, bool]]:
    """The hooks trusted in the person's own Codex, by key: Codex's hash and whether it is on."""
    from omnigent.inner.codex_config_files import read_config

    try:
        config = read_config(module._codex_home_config_source_from_env() / "config.toml")
        states = config["hooks"]["state"].items()
        return {
            key: (state["trusted_hash"], state.get("enabled", True))
            for key, state in states
            if "trusted_hash" in state  # Codex also keeps whether an untrusted hook is on
        }
    except (LookupError, AttributeError, TypeError):
        return {}  # without a readable answer, nobody trusted anything


def _same_hook(one: str, other: str) -> bool:
    """Whether two trust keys, ``<file>:<event>:<group>:<number>``, name one hook.

    On Windows, a folder mostly opens under any spelling of its letters.
    """
    (file, *place), (other_file, *other_place) = one.rsplit(":", 3), other.rsplit(":", 3)
    return one == other or (place == other_place and same_entry(file, other_file))


async def _switch_off_other_hooks(server: Any, client: Any, module: Any) -> None:
    """Let only Omnigent's hooks run, and those that the person trusted.

    The session's own configuration can hold trust that an earlier start gave to every hook.
    """
    import asyncio

    own = await asyncio.to_thread(_own_commands, server, module)
    trusted = await asyncio.to_thread(_trusted_by_the_person, module)

    async def changes() -> dict[str, dict[str, Any]]:
        listed = await client.request("hooks/list", {"cwds": [str(server.cwd)]})
        found = {}
        for hook in module._our_hooks_from_list(listed, str(server.cwd), None):
            command, digest = str(hook.get("command")), hook.get("currentHash")
            if (
                command in own
                or not digest
                or hook.get("source") == "sessionFlags"
                or hook.get("trustStatus") == "managed"
                # The person at the terminal reviews hooks, but upstream trusted this one.
                or not (server.trust_all_hooks or module._POLICY_HOOK_MODULE in command)
            ):
                continue
            # The hash does not cover the folder: the same text runs another repository's own
            # script. The person's own hooks are a copy here, so their keys differ.
            anywhere = hook.get("source") != "project"
            given = [
                on
                for key, (known, on) in trusted.items()
                if known == digest and (anywhere or _same_hook(key, hook["key"]))
            ]
            allowed = any(given)
            server.hooks_left_off += not given
            if hook.get("trustStatus") != "trusted" or hook.get("enabled", True) != allowed:
                # Codex asks the person about a hook without a trusted hash, also when it is off.
                found[str(hook["key"])] = {"trusted_hash": digest, "enabled": allowed}
        return found

    server.hooks_left_off = 0
    if state := await changes():
        edit = {"keyPath": "hooks.state", "mergeStrategy": "upsert", "value": state}
        await client.request("config/batchWrite", {"edits": [edit], "reloadUserConfig": True})
        server.hooks_left_off = 0
        if await changes():
            raise RuntimeError("Codex did not switch off a hook that nobody trusted")
    if server.hooks_left_off:
        _logger.warning("%s", _hooks_off_note(server.hooks_left_off))


def _hooks_off_note(count: int) -> str:
    return (
        f"Codex hooks that are off in this session because you have not trusted them: {count}. "
        "To use them here, trust them with /hooks in your own Codex on this computer, then start "
        "the session again."
    )


def _tell_about_hooks(
    original: Callable[..., Awaitable[Any]], module: Any
) -> Callable[..., Awaitable[Any]]:
    @functools.wraps(original)
    async def _launch_codex(ctx: Any) -> Any:
        view = await original(ctx)
        server = module._AUTO_CODEX_APP_SERVERS.get(ctx.session_id)
        if count := getattr(server, "hooks_left_off", 0):
            code = "codex_hooks_off"
            note = functools.partial(
                launch_notes.post_note,
                ctx.server_client,
                ctx.session_id,
                code=code,
                note=_hooks_off_note(count),
                about=str(count),
            )
            launch_notes.hold(ctx.session_id, code, note)
        return view

    return _launch_codex


def _run_no_untrusted_hook(
    original: Callable[..., list[str]], module: Any
) -> Callable[..., list[str]]:
    @functools.wraps(original)
    def build_codex_remote_args(*, remote_url: str, **options: Any) -> list[str]:
        args = original(remote_url=remote_url, **options)
        _, session = _session_at(remote_url)
        if session is None or not session.server.trust_all_hooks:
            return args
        # With it, Codex runs each hook in the threads of the terminal, also one written later.
        return [arg for arg in args if arg != module._CODEX_BYPASS_HOOK_TRUST_FLAG]

    return build_codex_remote_args


def _verify_the_check(
    original: Callable[..., Awaitable[None]], module: Any
) -> Callable[..., Awaitable[None]]:
    async def untrusted(server: Any, client: Any) -> list[dict[str, Any]]:
        listed = await client.request("hooks/list", {"cwds": [str(server.cwd)]})
        hooks = module._our_policy_hooks_from_list(listed, str(server.cwd))
        # A hook of a file can carry the same command.
        found = [hook for hook in hooks if hook.get("source") == "sessionFlags"]
        if len(found) < len(_EVENTS):
            from omnigent.inner.codex_sdk_policy_hook import CONFIG_UNREADABLE, codex_config_errors

            if errors := codex_config_errors(listed, server.codex_home, server.cwd):
                raise RuntimeError(CONFIG_UNREADABLE + errors)
            raise RuntimeError("Codex did not load the Omnigent policy hook")
        return [h for h in found if h.get("trustStatus") not in module._TRUSTED_HOOK_STATUSES]

    async def trust(server: Any, client: Any) -> None:
        trust_all, server.trust_all_hooks = server.trust_all_hooks, False
        try:
            await original(server, client=client)
        finally:
            server.trust_all_hooks = trust_all
        await _switch_off_other_hooks(server, client, module)

    @functools.wraps(original)
    async def _trust_policy_hooks(self: Any, *, client: Any = None) -> None:
        if client is None or not any(
            option.startswith(_OURS) for option in self._app_server_feature_overrides
        ):
            await original(self, client=client)
            return
        differing = await untrusted(self, client)
        if not differing:
            await trust(self, client)
            return
        # This Codex counts its hash differently. It said how, so start it once more with that.
        for hook in differing:
            _counted[hook["key"], hook["command"]] = str(hook.get("currentHash"))
        await self.close()
        listen = self.listen_url or f"unix://{self.socket_path}"
        if listen.startswith("unix://"):
            self.socket_path.unlink(missing_ok=True)
        await self._spawn_app_server_process(listen)
        client = await self._wait_until_ready()
        try:
            if await untrusted(self, client):
                raise RuntimeError("Codex does not trust the Omnigent policy hook")
            await trust(self, client)
        finally:
            await client.close()

    return _trust_policy_hooks


def _refuse_an_unchecked_start(
    original: Callable[[Any, str], None], _module: Any
) -> Callable[[Any, str], None]:
    @functools.wraps(original)
    def _disable_policy_hook(self: Any, reason: str) -> None:
        # A broken configuration, also one in the repository, would switch the check off.
        if self.ap_server_url and self.session_id:
            from omnigent.errors import ErrorCode, OmnigentError
            from omnigent.inner.codex_sdk_policy_hook import CONFIG_UNREADABLE

            # The chat keeps the first 256 characters, so the cause must come early.
            message = reason.removeprefix("Codex policy hook could not be trusted: ")
            if not message.startswith(CONFIG_UNREADABLE):
                message = (
                    "Codex was not started, because policies could not check its tool calls. "
                    f"Correct this, then start the session again: {message}"
                )
            raise OmnigentError(message, code=ErrorCode.HARNESS_NOT_CONFIGURED)
        original(self, reason)

    return _disable_policy_hook


def _session_at(url: str) -> tuple[str, _Session | None]:
    """The secret and the session of the app-server at *url*."""
    # The newest: an earlier Codex can have had the same address.
    for secret, session in reversed(list(_sessions.items())):
        server = session.server  # none for a Claude Code terminal
        if server and url == (server.listen_url or f"unix://{server.socket_path}"):
            return secret, session
    return "", None


def _end_what_is_left(secret: str) -> None:
    """End a hook that lost the program around it: it would keep its question open."""
    import psutil

    for process in psutil.process_iter(["cmdline"]):
        if any(secret in argument for argument in process.info["cmdline"] or ()):
            with contextlib.suppress(psutil.Error):
                process.kill()


def _end_codex_without_an_answer(
    original: Callable[..., Awaitable[None]], module: Any
) -> Callable[..., Awaitable[None]]:
    @functools.wraps(original)
    async def _reader_loop(self: Any) -> None:
        import asyncio

        from omnigent.inner.codex_sdk_policy_hook import CHECK_ENDED

        secret, session = _session_at(self._ws_url or f"unix://{self._socket_path}")
        put = self._events.put

        def ours_ended(run: dict[str, Any]) -> bool:
            return run.get("source") == "sessionFlags"

        async def watched(message: dict[str, Any]) -> None:
            if session is None or not session.let_run.ended_unanswered(message, ours_ended):
                await put(message)
                return
            # First of all: Codex starts the command a moment after this report.
            module._kill_process_tree(session.server.proc)
            _logger.warning("Codex was ended: its policy hook ended without an answer")
            await put(message)
            turn = {"id": message["params"].get("turnId"), "status": "failed"}
            params = {
                "threadId": message["params"]["threadId"],
                "turn": {**turn, "error": {"message": CHECK_ENDED}},
            }
            await put({"method": "turn/completed", "params": params})
            await asyncio.to_thread(_end_what_is_left, secret)

        self._events.put = watched
        await original(self)

    return _reader_loop


def _name_the_broken_file(
    original: Callable[..., Awaitable[Any]], module: Any
) -> Callable[..., Awaitable[Any]]:
    async def errors(server: Any) -> str:
        from omnigent.inner.codex_sdk_policy_hook import codex_config_errors

        selected = module._MODEL_PROVIDER_OVERRIDE_PREFIX
        executable, *arguments = server.app_server_command or (server.codex_path,)
        async with module._discovery_app_server_client(
            codex_path=executable,
            env={**server.env, "CODEX_HOME": str(server.codex_home)},
            cwd=server.cwd,
            client_name="omnigent-codex-config-probe",
            config_overrides=[o for o in server.config_overrides if not o.startswith(selected)],
            launch_args=arguments,
        ) as client:
            listed = await client.request("hooks/list", {"cwds": [str(server.cwd)]})
            return codex_config_errors(listed, server.codex_home, server.cwd)

    @functools.wraps(original)
    async def _wait_until_ready(self: Any) -> Any:
        try:
            return await original(self)
        except module.CodexModelProviderMissingError as missing:
            import asyncio

            from omnigent.errors import ErrorCode, OmnigentError
            from omnigent.inner.codex_sdk_policy_hook import CONFIG_UNREADABLE

            # One broken file, also one of the repository, makes Codex drop all of them, and with
            # them the provider that the launch selects. It says so only without that selection.
            cause = ""
            try:
                async with asyncio.timeout(module._PROVIDER_CONFIG_PROBE_TIMEOUT_SECONDS):
                    cause = await errors(self)
            except Exception:
                _logger.warning("Could not ask Codex for its configuration errors", exc_info=True)
            if not cause:
                raise
            raise OmnigentError(
                CONFIG_UNREADABLE + cause, code=ErrorCode.HARNESS_NOT_CONFIGURED
            ) from missing

    return _wait_until_ready


def _follow_the_session(original: Callable[..., None], _module: Any) -> Callable[..., None]:
    @functools.wraps(original)
    def write_bridge_state(bridge_dir: Path, state: Any) -> None:
        # Its callers have the id from the server, never from the file.
        for session in list(_sessions.values()):
            if _key(session.folder) == _key(bridge_dir):
                session.session_id = state.session_id
        original(bridge_dir, state)

    return write_bridge_state


def _remember_the_relay(original: Callable[..., Any], _module: Any) -> Callable[..., Any]:
    @functools.wraps(original)
    def start_tool_relay(*, bridge_dir: Path, **options: Any) -> Any:
        relay = original(bridge_dir=bridge_dir, **options)
        _relays[_key(bridge_dir)] = relay
        return relay

    return start_tool_relay


def ask_the_launcher(address: str) -> dict[str, Any]:
    import httpx

    # A burst of calls can fill the listener's queue for a moment.
    transport = httpx.HTTPTransport(retries=3)
    with httpx.Client(transport=transport, timeout=30, trust_env=False) as client:
        response = client.get(address)
        response.raise_for_status()
        return dict(response.json())


def _believe_the_launcher(original: Callable[..., int], module: Any) -> Callable[..., int]:
    read_config = module.read_policy_hook_config
    read_relay = module.read_relay_policy_config

    def evaluate(argv: list[str], address: str) -> int:
        facts = ask_the_launcher(address)

        def relay(bridge_dir: Path) -> tuple[str, str, str] | None:
            key = (read_relay(bridge_dir) or (None, None))[1]
            return (facts["relay"][0], key, facts["relay"][1]) if facts["relay"] and key else None

        def config(bridge_dir: Path) -> dict[str, Any]:
            headers = (read_config(bridge_dir) or {}).get("ap_auth_headers")
            return {"ap_server_url": facts["server_url"], "ap_auth_headers": headers}

        # This process answers for one call only.
        module.read_bridge_state = lambda _dir: SimpleNamespace(session_id=facts["session_id"])
        module.read_relay_policy_config = relay
        module.read_policy_hook_config = config
        return original(argv)

    @functools.wraps(original)
    def _main_evaluate_policy(argv: list[str]) -> int:
        flag, _, address = argv[-1].partition("=") if argv else ("", "", "")
        if flag != _FLAG:
            return original(argv)
        event = "PreToolUse"
        try:
            raw = sys.stdin.read()
            sys.stdin = io.StringIO(raw)
            payload = json.loads(raw)
            event = payload.get("hook_event_name", event)
            with contextlib.redirect_stdout(io.StringIO()) as written:
                code = evaluate(argv[:-1], address)
            answer = written.getvalue()
            verdict = json.loads(answer or "{}").get("hookSpecificOutput", {})
            if event == "PreToolUse" and verdict.get("permissionDecision") != "deny":
                ask_the_launcher(f"{address}/{quote(payload['tool_use_id'], safe='')}")
            sys.stdout.write(answer)
            return code
        except Exception as error:  # noqa: BLE001 - Codex runs a call whose hook fails
            # As upstream answers without a verdict: nothing can stop a tool that has run.
            failed = module.fail_ask_hook_output(event, type(error).__name__)
            sys.stdout.write(json.dumps(failed) if failed else "")
            return 0

    return _main_evaluate_policy


_APP_SERVER = "omnigent.harnesses.codex_native.app_server"
for _module, _attr, _factory, _fingerprint, _reason, _layer in (
    (
        _APP_SERVER,
        "CodexNativeAppServer._spawn_app_server_process",
        _start_with_the_check,
        "b236ef03aff3f51b",
        "register the tool check where the agent's shell cannot change it",
        2,
    ),
    (
        _APP_SERVER,
        "CodexNativeAppServer._trust_policy_hooks",
        _verify_the_check,
        "7423339d908743f5",
        "make sure that Codex took the tool check of its launch arguments",
        0,
    ),
    (
        _APP_SERVER,
        "CodexNativeAppServer._disable_policy_hook",
        _refuse_an_unchecked_start,
        "65d9e92b835c48e0",
        "start no Codex terminal whose tool calls would run unchecked",
        0,
    ),
    (
        _APP_SERVER,
        "CodexAppServerClient._reader_loop",
        _end_codex_without_an_answer,
        "303c8ceb3d493b3b",
        "end Codex when the tool check was ended before it had an answer",
        0,
    ),
    (
        _APP_SERVER,
        "CodexNativeAppServer._wait_until_ready",
        _name_the_broken_file,
        "06446c547a90d18e",
        "name the broken file that made Codex lose its model provider",
        0,
    ),
    (
        _APP_SERVER,
        "build_codex_remote_args",
        _run_no_untrusted_hook,
        "c0b1316d50eb474b",
        "run no hook that nobody trusted in the threads of a Codex terminal",
        0,
    ),
    (
        "omnigent.runner.native.orchestration",
        "_launch_codex",
        _tell_about_hooks,
        "bf7c753891bee26f",
        "tell the person that hooks are off and how to trust them",
        1,
    ),
    (
        "omnigent.harnesses.codex_native.bridge",
        "write_bridge_state",
        _follow_the_session,
        "b56453d4d8ded7f5",
        "tell the tool check which session the terminal belongs to",
        0,
    ),
    (
        "omnigent.harnesses.claude_native.bridge",
        "start_tool_relay",
        _remember_the_relay,
        "ecbeb18dfc7a67e0",
        "tell the tool check of a Codex terminal where the relay is",
        2,
    ),
    (
        "omnigent.harnesses.codex_native.hook",
        "_main_evaluate_policy",
        _believe_the_launcher,
        "38bbb32470a45adf",
        "judge a tool call without believing the bridge folder",
        0,
    ),
):
    register(Patch(_module, _attr, _factory, _fingerprint, _reason, layer=_layer))
