"""Gate the Codex SDK harness's own tools (shell, apply_patch, MCP) through Omnigent policies.

The SDK executor runs Codex with ``approvalPolicy: "never"``, so Codex's native
tools never reach the executor's ``_policy_evaluator``. A ``PreToolUse`` command
hook closes that gap: Codex runs this module per tool call, the hook forwards
the payload over loopback to a :class:`CodexPolicyGate` in the executor
process, and the gate asks the executor's tool-event port (so a server-side ASK still
parks for a human). An unreachable gate denies the call.

Codex runs a call when a program ended its hook: PowerShell does not wait for the hook, so its
exit code is lost. The gate therefore remembers the calls that it let run, and Codex is ended when
it reports the end of the hook for any other call. The command can have started a moment before.

Not Windows-specific: the wrappers in :mod:`omnigent._fork.codex_sdk_policy`
apply on every platform. Shell calls are named ``PowerShell`` on Windows.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import contextlib
import functools
import json
import logging
import os
import re
import secrets
import shlex
import socket
import sys
from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnigent.harnesses.codex_native.app_server import CodexRequestFn
    from omnigent.inner.codex_worker import CodexWorkerLaunch

logger = logging.getLogger(__name__)

HOOK_MODULE = "omnigent.inner.codex_sdk_policy_hook"
ENDPOINT_FILE = "omnigent_policy_gate.json"
_OWNER_ATTR = "_omnigent_policy_owner"
_SERVER_JUDGED_ATTR = "_omnigent_server_judged_tools"
# Every agent has it. An API caller's tool of this name is left out (caller_tool_names.py).
ON_EVERY_AGENT = "load_skill"
_PRE_TOOL_USE = "PreToolUse"
# A server-side ASK parks until a human answers, so Codex waits as long as the
# native policy hook does; the deciding policy's ask_timeout is the real cap.
HOOK_TIMEOUT_SECONDS = 86400
_CONNECT_TIMEOUT_SECONDS = 10.0
CHECK_ENDED = (
    "Codex was ended, because a program ended Omnigent's check of a tool call before it had an "
    "answer. Send your message again to start Codex again."
)
# Set while a session starts so the worker-preparation wrapper can register the hook.
_STARTING_GATE: ContextVar[CodexPolicyGate | None] = ContextVar(
    "codex_sdk_policy_gate", default=None
)
_VERSION_CACHE: dict[tuple[str, tuple[int, int, int, int]], tuple[int, int, int] | None] = {}
CONFIG_UNREADABLE = (
    "Codex was not started, because it cannot read its configuration. Correct this, then start "
    "the session again: "
)
# Where Codex's configuration errors repeat the file: the line itself, or the refused value.
_QUOTED_LINES = re.compile(r"\n(?: *\d* *\|.*\n)+")
_QUOTED_VALUE = re.compile(
    r"""(invalid (?:type|value): [a-z ]+|unknown variant) (?:".*"|`.*`)(?=, expected)""",
    re.DOTALL,
)


class LetRun:
    """The calls that the policy hook of one Codex let run, compared with Codex's reports.

    Codex runs a call when its hook ends without an objection, also when a program ended the hook.
    An id counts for one report, because a model server can repeat ids. An interrupted call has no
    report, so its id stays.
    """

    def __init__(self) -> None:
        self._calls: list[str] = []
        # What each report meant: every connection to Codex gets the same ones.
        self._reports: dict[tuple[object, ...], bool] = {}
        self._lock = Lock()
        self._warned = False

    def add(self, call: str) -> None:
        with self._lock:
            self._calls.append(call)

    def _warn_once(self, what: str, which: object) -> None:
        if not self._warned:
            self._warned = True
            logger.warning(
                "Codex %s (%s). Codex will not be ended when a program ends the hook before it "
                "has an answer.",
                what,
                which,
            )

    def ended_unanswered(
        self, message: dict[str, Any], ours: Callable[[dict[str, Any]], bool]
    ) -> bool:
        """Whether *message* reports our hook without an objection for a call it did not let run.

        :param ours: Tells from the ``run`` of a report whether it is about our hook.
        """
        if message.get("method") == "item/completed":
            # Codex reports the hook of a call before the call itself.
            item = message["params"]["item"].get("id")
            with self._lock:
                missed = item in self._calls
            if missed:
                self._warn_once("reported no end of the policy hook for a tool call", item)
            return False
        if message.get("method") != "hook/completed":
            return False
        params = message["params"]
        run = params["run"]
        if run.get("eventName") != "preToolUse" or not ours(run):
            return False
        call = str(run.get("id")).partition(f"{run.get('sourcePath')}:")[2]
        if not call:
            self._warn_once("reported a policy hook but names no tool call", run.get("id"))
            return False
        times = (run.get(name) for name in ("startedAt", "completedAt", "durationMs"))
        report = (params.get("threadId"), params.get("turnId"), run["id"], *times)
        with self._lock:
            if report not in self._reports:
                known = call in self._calls
                if known:
                    self._calls.remove(call)
                self._reports[report] = not known and run.get("status") == "completed"
            return self._reports[report]


def _deny(reason: str) -> dict[str, object] | None:
    from omnigent.native.native_policy_hook import evaluation_response_to_hook_output

    response: dict[str, object] = {"result": "POLICY_ACTION_DENY", "reason": reason}
    return evaluation_response_to_hook_output(_PRE_TOOL_USE, response)


def _unavailable(detail: str) -> dict[str, object] | None:
    from omnigent.native.native_policy_hook import fail_closed_hook_output

    return fail_closed_hook_output(_PRE_TOOL_USE, detail)


class CodexPolicyGate:
    """Loopback endpoint that answers one Codex session's ``PreToolUse`` hooks."""

    def __init__(self, owner: object) -> None:
        self._owner = owner
        self._token = secrets.token_urlsafe(32)
        self._server: asyncio.Server | None = None
        self.port: int | None = None
        self.registered = False
        # A session without Codex's own tools has nothing for the hook to check.
        self.own_tools = True
        # A signer relays the model traffic of a session whose sandbox has no network.
        self.signed = False
        self.let_run = LetRun()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    def close(self) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        loop = server.get_loop()
        try:
            running: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not loop and loop.is_running():
            loop.call_soon_threadsafe(server.close)
        elif not loop.is_closed():
            server.close()

    async def decide(self, payload: object) -> dict[str, object] | None:
        """Return Codex's hook output for one ``PreToolUse`` payload (``None`` allows)."""
        if not isinstance(payload, dict):
            return _unavailable("the hook payload was unreadable")
        from omnigent.runtime.tool_events import ToolCallEvent, tool_event_port

        name = str(payload.get("tool_name") or "")
        # Omnigent's own tools are gated where they are dispatched. They reach Codex under their
        # bare names, so an MCP server named ``omnigent`` here is the user's own.
        # The server judges the tools of the agent's MCP servers when the runner calls them.
        if name.startswith("sys_") or name in getattr(self._owner, _SERVER_JUDGED_ATTR, ()):
            return None
        event = ToolCallEvent(
            harness="codex",
            call_id=None,
            vendor_name=name,
            vendor_kind=None,
            arguments=payload.get("tool_input") or {},
            cwd=payload.get("cwd"),
            source="pre_tool_hook",
        )
        port = tool_event_port(self._owner)
        call = port.policy_call(event)
        decision = await port.pre_tool(event)
        allowed, reason = decision.action == "allow", decision.reason
        if decision.action == "ask":
            handler = getattr(self._owner, "_elicitation_handler", None)
            allowed = handler is not None and await handler(call.name, call.arguments)
            reason = reason or "Approval required by Omnigent policy"
        logger.info(
            "codex policy gate: tool=%s verdict=%s allowed=%s",
            call.name,
            decision.verdict,
            allowed,
        )
        if allowed:
            return None
        if not decision.verdict:
            return _unavailable(reason)
        return _deny(reason or f"Denied by Omnigent policy ({decision.verdict}).")

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, begun: bytes = b""
    ) -> None:
        """Answer one request: its length and a line end, then the request as JSON.

        A sender that closed its side to mark the end would lose the answer on Windows, which
        drops such a connection after two minutes. A person may take longer.

        :param begun: What was already read of the request.
        """
        try:
            length = int(begun + await reader.readline())
            request = json.loads(await reader.readexactly(length))
            token = request.get("token") if isinstance(request, dict) else None
            if not isinstance(token, str) or not secrets.compare_digest(token, self._token):
                logger.warning("codex policy gate: rejected a request with a bad token")
                return
            payload = request.get("payload")
            output = await self.decide(payload)
            if output is None and (call := payload.get("tool_use_id")):
                self.let_run.add(call)
            writer.write(json.dumps({"output": output}).encode("utf-8"))
            await writer.drain()
        except Exception:
            logger.exception("codex policy gate: request failed")
        finally:
            writer.close()

    def hooks_settings(
        self, codex_home: Path, python_executable: str | None = None
    ) -> dict[str, object]:
        """Build the catch-all ``PreToolUse`` entry that runs this module's hook."""
        from omnigent.inner.codex_windows_env import windows_hook_command

        python = python_executable or sys.executable
        command = windows_hook_command(python, HOOK_MODULE, "evaluate-policy", codex_home)
        if command is None:
            argv = [python, "-I", "-m", HOOK_MODULE, "evaluate-policy"]
            command = shlex.join([*argv, "--bridge-dir", str(codex_home)])
        hook = {
            "type": "command",
            "command": command,
            "timeout": HOOK_TIMEOUT_SECONDS,
            "onFailure": "block",
        }
        return {"hooks": {_PRE_TOOL_USE: [{"hooks": [hook]}]}}

    def register(self, codex_home: Path, launch: CodexWorkerLaunch) -> None:
        """Advertise the endpoint and merge the hook into the home's ``hooks.json``."""
        from omnigent.inner.codex_executor import write_codex_hooks_file

        if launch.sandboxed and not launch.allow_network:
            # Rules for the outgoing traffic, or a signer, also take the network away. Such
            # sessions start without the check, because nobody can allow them the network.
            if self.own_tools and launch._egress_handle is None and not self.signed:
                raise RuntimeError(
                    "Codex was not started because policies cannot check its tool calls in a "
                    "sandbox without network. Allow the network in the agent's sandbox, or use "
                    "another harness."
                )
            if self.own_tools:
                logger.warning(
                    "codex policy gate: the sandboxed worker cannot reach loopback; "
                    "Codex's own tools are not policy-gated in this session"
                )
            return
        endpoint = codex_home / ENDPOINT_FILE
        fd = os.open(endpoint, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"port": self.port, "token": self._token}, handle)
        hooks_path = codex_home / "hooks.json"
        existing: list[dict[str, object]] = []
        # A regular file is the routing hooks or a copy of the user's; a symlink merges below.
        if hooks_path.is_file() and not hooks_path.is_symlink():
            with contextlib.suppress(OSError, ValueError):
                loaded = json.loads(hooks_path.read_text(encoding="utf-8"))
                existing = [loaded] if isinstance(loaded, dict) else []
        write_codex_hooks_file(codex_home, [self.hooks_settings(codex_home), *existing])
        self.registered = True
        logger.info("codex policy gate: PreToolUse hook registered on port %s", self.port)


def _unchecked_tools(detail: str, config_errors: str = "") -> RuntimeError:
    """What to tell the person when the hook stays off; the log gets *detail*."""
    logger.warning("codex policy gate: %s", detail)
    if config_errors:
        return RuntimeError(CONFIG_UNREADABLE + config_errors)
    return RuntimeError(
        "Codex was not started because policies could not check its tool calls. Start the session "
        "again. If it keeps happening, tell your administrator."
    )


def _without_quotes(text: str) -> str:
    """*text* of Codex without the lines and values of a file it repeats: they can be secrets.

    The file, the position and the reason stay.
    """
    from omnigent.harnesses.diagnostics import sanitize_diagnostic_text

    return sanitize_diagnostic_text(_QUOTED_VALUE.sub(r"\1", _QUOTED_LINES.sub(": ", text)))


def _missing_files(text: str, home: Path, cwd: Path) -> str:
    """The settings behind a *text* of Codex that says only that some file is missing."""
    from omnigent.inner.codex_config_files import missing_config_files

    # Windows translates the words, not the number: no such file, no such folder.
    if not re.search(r"\(os error [23]\)", text):
        return ""
    return "; ".join(missing_config_files(home, cwd))


def codex_config_errors(listed: dict[str, Any], home: Path, cwd: Path) -> str:
    """Why Codex could not load its configuration, from a ``hooks/list`` answer.

    Codex then lists no hook at all and runs on its defaults.
    """
    entries = (listed.get("result") or listed).get("data") or []
    messages = [
        str(error.get("message")) for entry in entries for error in entry.get("errors", [])
    ]
    named = (_missing_files(text, home, cwd) or _without_quotes(text) for text in messages)
    return "; ".join(dict.fromkeys(named))


async def trust_policy_hooks(
    request: CodexRequestFn, *, home: Path, cwd: str
) -> list[dict[str, Any]]:
    """Trust the gate's hook (app-server threads skip untrusted hooks); raise if it stays off.

    :returns: The hook as Codex lists it.
    """
    from omnigent.harnesses.codex_native.app_server import (
        _TRUSTED_HOOK_STATUSES,
        _hooks_list_diagnostics,
        _our_hooks_from_list,
        _persist_hook_trust,
        _untrusted_hook_detail,
    )

    def found(listed: dict[str, object]) -> list[dict[str, Any]]:
        ours = _our_hooks_from_list(listed, cwd, HOOK_MODULE)
        if not ours:
            errors = codex_config_errors(listed, home, Path(cwd))
            raise _unchecked_tools(
                f"hook was not discovered: {_hooks_list_diagnostics(listed, cwd)}. "
                f"Codex's configuration errors: {errors or 'none'}",
                errors,
            )
        return ours

    def untrusted(hooks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [hook for hook in hooks if hook.get("trustStatus") not in _TRUSTED_HOOK_STATUSES]

    ours = found(await request("hooks/list", {"cwds": [cwd]}))
    if pending := untrusted(ours):
        await _persist_hook_trust(request, pending)
        ours = found(await request("hooks/list", {"cwds": [cwd]}))
        if still := untrusted(ours):
            raise _unchecked_tools(f"hook still untrusted: {_untrusted_hook_detail(still)}")
    return ours


def _end_codex_without_an_answer(
    module: Any, session: Any, gate: CodexPolicyGate, hooks: list[dict[str, Any]]
) -> None:
    """End Codex when one of *hooks* ends for a call that *gate* did not let run."""
    # Codex numbers all hooks, and its reports carry the same numbers as its list.
    listed = [(hook.get("sourcePath"), hook.get("displayOrder")) for hook in hooks]
    put = session._events.put

    def ours(run: dict[str, Any]) -> bool:
        return (run.get("sourcePath"), run.get("displayOrder")) in listed

    async def watched(message: dict[str, Any]) -> None:
        if not gate.let_run.ended_unanswered(message, ours):
            await put(message)
            return
        # First of all: Codex starts the command a moment after this report.
        module._kill_process_tree(session._proc)
        logger.warning("Codex was ended: its policy hook ended without an answer")
        session._note_transport_closed(CHECK_ENDED, clean_eof=False)

    session._events.put = watched


def server_judged_tools(tools: Iterable[Mapping[str, object]]) -> frozenset[str]:
    """The names in *tools*, beside ``sys_`` ones, that the runner calls through the server.

    The runner lists ``server__tool`` names flat. A tool of the API caller has a ``function``
    object, and loses its ``type`` with it: the caller runs that one, so only the hook can judge
    it. Codex's names for its own MCP tools start with ``mcp__``. Omnigent's other tools look like
    the caller's here, so the hook judges them too, except the one that every agent has.
    """
    return frozenset(
        name
        for tool in tools
        if isinstance(name := tool.get("name"), str)
        if name == ON_EVERY_AGENT
        or (
            tool.get("type") == "function"
            and "function" not in tool
            and "__" in name
            and not name.startswith("mcp__")
        )
    )


def wrap_run_turn(original: Callable[..., Any]) -> Callable[..., Any]:
    """Tell the gate which of the turn's tools the server judges."""

    @functools.wraps(original)
    def run_turn(self: Any, messages: Any, tools: Any, *args: Any, **kwargs: Any) -> Any:
        setattr(self, _SERVER_JUDGED_ATTR, server_judged_tools(tools))
        return original(self, messages, tools, *args, **kwargs)

    return run_turn


def attach_policy_owner(session: object, owner: object) -> None:
    """Let *session* gate tools through *owner*'s ``_policy_evaluator``."""
    with contextlib.suppress(AttributeError):
        setattr(session, _OWNER_ATTR, owner)


async def _gate_for(module: Any, session: Any) -> CodexPolicyGate | None:
    owner = getattr(session, _OWNER_ATTR, None)
    if getattr(owner, "_policy_evaluator", None) is None:
        return None
    from omnigent.harnesses.codex_native.app_server import _MIN_POLICY_HOOK_CODEX_VERSION

    # Cached per binary: an unchanged codex keeps its version across sessions.
    identity = module._codex_binary_identity(session._codex_path)
    key = (session._codex_path, identity)
    if identity is not None and key in _VERSION_CACHE:
        version = _VERSION_CACHE[key]
    else:
        version = await module._codex_cli_version(session._codex_path)
        if identity is not None:
            _VERSION_CACHE[key] = version
    if version is not None and version < _MIN_POLICY_HOOK_CODEX_VERSION:
        raise RuntimeError(
            f"Codex {'.'.join(map(str, version))} is too old for policies to check its tool "
            f"calls. Update Codex to {'.'.join(map(str, _MIN_POLICY_HOOK_CODEX_VERSION))} or "
            "newer, then start the session again."
        )
    gate = CodexPolicyGate(owner)
    gate.own_tools = not getattr(session, "_disable_native_tools", False)
    gate.signed = getattr(session, "_signer_factory", None) is not None
    await gate.start()
    return gate


def wrap_ensure_app_session(original: Callable[..., Any]) -> Callable[..., Any]:
    """Hand each Codex session the executor whose evaluator gates its tools."""

    @functools.wraps(original)
    async def _ensure_app_session(self: Any, *args: Any, **kwargs: Any) -> Any:
        session = await original(self, *args, **kwargs)
        attach_policy_owner(session, self)
        return session

    return _ensure_app_session


async def _start_or_name_the_file(
    module: Any, original: Callable[[Any], Any], session: Any
) -> None:
    from omnigent.errors import HarnessTransportClosedError
    from omnigent.inner.codex_config_files import missing_config_files

    try:
        await original(session)
    except HarnessTransportClosedError as ended:
        # Codex drops its whole configuration, also the provider that the launch selects, and
        # then ends over that provider. The session's home is gone by now: ask its source.
        if not any("Model provider" in line for line in session._recent_stderr):
            raise
        source = module._codex_home_config_source_from_env(
            session._home_env_var, session._home_dir_name
        )
        if not (missing := missing_config_files(source, Path(session._cwd or os.getcwd()))):
            raise
        raise RuntimeError(CONFIG_UNREADABLE + "; ".join(missing)) from ended


def wrap_start_unchecked(module: Any, original: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """Run a policy gate for the session's lifetime and trust its hook once Codex is up."""

    @functools.wraps(original)
    async def _start_unchecked(self: Any) -> None:
        gate = None if self._started else await _gate_for(module, self)
        if gate is None:
            await _start_or_name_the_file(module, original, self)
            return
        token = _STARTING_GATE.set(gate)
        try:
            await _start_or_name_the_file(module, original, self)
            if gate.registered and self._started:
                home, cwd = self._codex_home_dir, self._cwd or os.getcwd()
                hooks = await trust_policy_hooks(self._request, home=home, cwd=cwd)
                _end_codex_without_an_answer(module, self, gate, hooks)
        except BaseException:
            gate.close()
            raise
        finally:
            _STARTING_GATE.reset(token)
        reader = self._reader_task
        if not gate.registered or reader is None or reader.done():
            gate.close()
        else:  # The gate serves this Codex process until its reader stops.
            reader.add_done_callback(lambda _task: gate.close())

    return _start_unchecked


def wrap_request(original: Callable[..., Any]) -> Callable[..., Any]:
    """Filter the refusal of a new thread: without the check nothing read the configuration yet."""

    @functools.wraps(original)
    async def _request(self: Any, method: str, params: Any) -> Any:
        try:
            return await original(self, method, params)
        except RuntimeError as refused:
            try:
                # The executor raises Codex's error object as text.
                error = ast.literal_eval(str(refused)) if method == "thread/start" else None
            except (ValueError, SyntaxError):
                error = None
            if not isinstance(error, dict) or "message" not in error:
                raise
        said = str(error["message"])
        missing = _missing_files(said, self._codex_home_dir, Path(self._cwd or os.getcwd()))
        message = CONFIG_UNREADABLE + missing if missing else _without_quotes(said)
        raise RuntimeError(str({**error, "message": message}))

    return _request


def wrap_prepare_codex_worker(original: Callable[..., Any]) -> Callable[..., Any]:
    """Register the hook once the worker's network reach is known, before Codex spawns."""

    @functools.wraps(original)
    def prepare_codex_worker(*args: Any, **kwargs: Any) -> Any:
        launch = original(*args, **kwargs)
        gate = _STARTING_GATE.get()
        if gate is not None:
            try:
                gate.register(Path(kwargs["codex_home"]), launch)
            except BaseException:
                launch.close()
                raise
        return launch

    return prepare_codex_worker


def ask_gate(directory: Path, payload: object) -> dict[str, object] | None:
    """Forward one hook payload to the session's gate; deny when it cannot answer."""
    try:
        endpoint = json.loads((directory / ENDPOINT_FILE).read_text(encoding="utf-8"))
        address = ("127.0.0.1", int(endpoint["port"]))
        body = json.dumps({"token": endpoint["token"], "payload": payload}).encode("utf-8")
        with socket.create_connection(address, timeout=_CONNECT_TIMEOUT_SECONDS) as sock:
            sock.settimeout(HOOK_TIMEOUT_SECONDS)
            # Both sides stay open until the answer; see CodexPolicyGate._serve.
            sock.sendall(b"%d\n%b" % (len(body), body))
            reply = b"".join(iter(lambda: sock.recv(65536), b""))
        output = json.loads(reply)["output"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return _unavailable(f"the policy gate is unreachable ({exc})")
    return output if isinstance(output, dict) else None


def main(argv: list[str] | None = None) -> int:
    """Codex ``PreToolUse`` hook entry point; the verdict is the JSON on stdout."""
    parser = argparse.ArgumentParser(prog=f"python -m {HOOK_MODULE}")
    parser.add_argument("subcommand", choices=["evaluate-policy"])
    parser.add_argument("--bridge-dir", required=True)
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        payload: object = json.loads(sys.stdin.read() or "null")
    except ValueError:
        payload = None
    output = ask_gate(Path(args.bridge_dir), payload)
    if output is not None:
        sys.stdout.write(json.dumps(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
