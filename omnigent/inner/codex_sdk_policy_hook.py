"""Gate the Codex SDK harness's own tools (shell, apply_patch, MCP) through Omnigent policies.

The SDK executor runs Codex with ``approvalPolicy: "never"``, so Codex's native
tools never reach the executor's ``_policy_evaluator``. A ``PreToolUse`` command
hook closes that gap: Codex runs this module per tool call, the hook forwards
the payload over loopback to a :class:`CodexPolicyGate` in the executor
process, and the gate asks the same evaluator the other SDK executors use (so a
server-side ASK still parks for a human). An unreachable gate denies the call.

Not Windows-specific: the wrappers in :mod:`omnigent._fork.codex_sdk_policy`
apply on every platform. Shell calls are named ``PowerShell`` on Windows.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import functools
import json
import logging
import os
import secrets
import shlex
import socket
import sys
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnigent.harnesses.codex_native.app_server import CodexRequestFn
    from omnigent.inner.codex_worker import CodexWorkerLaunch
    from omnigent.runtime.harnesses._scaffold import PolicyVerdictPayload

logger = logging.getLogger(__name__)

HOOK_MODULE = "omnigent.inner.codex_sdk_policy_hook"
ENDPOINT_FILE = "omnigent_policy_gate.json"
_OWNER_ATTR = "_omnigent_policy_owner"
_PRE_TOOL_USE = "PreToolUse"
_ALLOW_ACTIONS = frozenset({"POLICY_ACTION_ALLOW", "POLICY_ACTION_UNSPECIFIED"})
# A server-side ASK parks until a human answers, so Codex waits as long as the
# native policy hook does; the deciding policy's ask_timeout is the real cap.
HOOK_TIMEOUT_SECONDS = 86400
_CONNECT_TIMEOUT_SECONDS = 10.0
# Set while a session starts so the worker-preparation wrapper can register the hook.
_STARTING_GATE: ContextVar[CodexPolicyGate | None] = ContextVar(
    "codex_sdk_policy_gate", default=None
)
_VERSION_CACHE: dict[tuple[str, tuple[int, int, int, int]], tuple[int, int, int] | None] = {}
_PolicyEvaluator = Callable[[str, dict[str, object]], Awaitable["PolicyVerdictPayload"]]


def _deny(reason: str) -> dict[str, object] | None:
    from omnigent.native.native_policy_hook import evaluation_response_to_hook_output

    response: dict[str, object] = {"result": "POLICY_ACTION_DENY", "reason": reason}
    return evaluation_response_to_hook_output(_PRE_TOOL_USE, response)


def _unavailable(detail: str) -> dict[str, object] | None:
    from omnigent.native.native_policy_hook import fail_closed_hook_output

    return fail_closed_hook_output(_PRE_TOOL_USE, detail)


def _policy_call(payload: Mapping[str, object]) -> dict[str, object] | None:
    """Keep the native hook's resolved push target alongside the tool arguments."""
    from omnigent.harnesses.codex_native.windows_hook_dialect import as_powershell_calls
    from omnigent.native.native_policy_hook import hook_payload_to_evaluation_request

    request = hook_payload_to_evaluation_request(_PRE_TOOL_USE, dict(payload))
    if request is None:  # an Omnigent MCP tool, gated on its dispatch path
        return None
    data = as_powershell_calls(request)["event"]["data"]
    name = str(data.get("name") or "")
    # Omnigent's dynamic sys_* tools are gated when the runner dispatches them.
    if name.startswith("sys_"):
        return None
    return {**data, "name": name, "arguments": data.get("arguments") or {}}


class CodexPolicyGate:
    """Loopback endpoint that answers one Codex session's ``PreToolUse`` hooks."""

    def __init__(self, owner: object) -> None:
        self._owner = owner
        self._token = secrets.token_urlsafe(32)
        self._server: asyncio.Server | None = None
        self.port: int | None = None
        self.registered = False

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
        call = _policy_call(payload)
        if call is None:
            return None
        name, arguments = call["name"], call["arguments"]
        evaluator: _PolicyEvaluator | None = getattr(self._owner, "_policy_evaluator", None)
        if evaluator is None:
            return _unavailable("no policy evaluator is wired")
        try:
            verdict = await evaluator("PHASE_TOOL_CALL", call)
        except Exception:
            logger.exception("codex policy gate: evaluation failed tool=%s", name)
            return _unavailable("the policy evaluation failed")
        action = getattr(verdict, "action", None)
        reason = getattr(verdict, "reason", None) or ""
        if action == "POLICY_ACTION_ASK":
            handler = getattr(self._owner, "_elicitation_handler", None)
            if handler is not None and await handler(name, arguments):
                action = "POLICY_ACTION_ALLOW"
            else:
                reason = reason or "Approval required by Omnigent policy"
        logger.info("codex policy gate: tool=%s verdict=%s", name, action)
        if action in _ALLOW_ACTIONS:
            return None
        return _deny(reason or f"Denied by Omnigent policy ({action}).")

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = json.loads(await reader.read())
            token = request.get("token") if isinstance(request, dict) else None
            if not isinstance(token, str) or not secrets.compare_digest(token, self._token):
                logger.warning("codex policy gate: rejected a request with a bad token")
                return
            output = await self.decide(request.get("payload"))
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
        hook = {"type": "command", "command": command, "timeout": HOOK_TIMEOUT_SECONDS}
        return {"hooks": {_PRE_TOOL_USE: [{"hooks": [hook]}]}}

    def register(self, codex_home: Path, launch: CodexWorkerLaunch) -> None:
        """Advertise the endpoint and merge the hook into the home's ``hooks.json``."""
        from omnigent.inner.codex_executor import write_codex_hooks_file

        if launch.sandboxed and not launch.allow_network:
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


async def trust_policy_hooks(request: CodexRequestFn, *, cwd: str) -> None:
    """Trust the gate's hook (app-server threads skip untrusted hooks); raise if it stays off."""
    from omnigent.harnesses.codex_native.app_server import (
        _TRUSTED_HOOK_STATUSES,
        _hooks_list_diagnostics,
        _our_hooks_from_list,
        _persist_hook_trust,
        _untrusted_hook_detail,
    )

    def untrusted(listed: dict[str, object]) -> list[dict[str, object]]:
        ours = _our_hooks_from_list(listed, cwd, HOOK_MODULE)
        if not ours:
            raise RuntimeError(
                "Omnigent policy hook was not discovered; Codex tool policies would not "
                f"run. {_hooks_list_diagnostics(listed, cwd)}."
            )
        return [hook for hook in ours if hook.get("trustStatus") not in _TRUSTED_HOOK_STATUSES]

    pending = untrusted(await request("hooks/list", {"cwds": [cwd]}))
    if not pending:
        return
    await _persist_hook_trust(request, pending)
    still = untrusted(await request("hooks/list", {"cwds": [cwd]}))
    if still:
        raise RuntimeError(
            "Omnigent policy hook still untrusted; Codex tool policies would not run: "
            f"{_untrusted_hook_detail(still)}."
        )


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
            f"Codex {'.'.join(map(str, version))} cannot trust the Omnigent policy hook, so its "
            f"tools would run without policies. Upgrade Codex to "
            f"{'.'.join(map(str, _MIN_POLICY_HOOK_CODEX_VERSION))} or newer."
        )
    gate = CodexPolicyGate(owner)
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


def wrap_start_unchecked(module: Any, original: Callable[[Any], Any]) -> Callable[[Any], Any]:
    """Run a policy gate for the session's lifetime and trust its hook once Codex is up."""

    @functools.wraps(original)
    async def _start_unchecked(self: Any) -> None:
        gate = None if self._started else await _gate_for(module, self)
        if gate is None:
            await original(self)
            return
        token = _STARTING_GATE.set(gate)
        try:
            await original(self)
            if gate.registered and self._started:
                await trust_policy_hooks(self._request, cwd=self._cwd or os.getcwd())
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
            sock.sendall(body)
            sock.shutdown(socket.SHUT_WR)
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
