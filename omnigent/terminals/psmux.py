"""psmux-backed terminal multiplexer for native Windows.

See :class:`~omnigent.inner.terminal.TerminalInstance` for the underlying
tmux-compatible machinery psmux implements.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from asyncio import wait_for
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path, PureWindowsPath
from typing import Any, TypeVar

from omnigent._platform import IS_WINDOWS
from omnigent.inner import terminal as terminal_module
from omnigent.inner.claude_windows import claude_terminal_program
from omnigent.inner.datamodel import OSEnvSpec, TerminalEnvSpec
from omnigent.inner.os_env import OSEnvironment, create_os_environment
from omnigent.inner.sandbox import SandboxPolicy, resolve_sandbox, with_additional_read_roots
from omnigent.inner.terminal import (
    TerminalInstance,
    build_terminal_os_env_spec,
    terminal_pane_environment,
)
from omnigent.native import owner_claim
from omnigent.native.mux import MUX_CONNECT_WAITS_S, mux_not_reached, psmux_on_path
from omnigent.native.mux import _psmux_on_path_cached as _psmux_on_path_cached

logger = logging.getLogger(__name__)


_PSMUX_LAUNCH_TIMEOUT_S = 30.0

# Every look at a pane costs a local port for two minutes, and new connections run into those.
# At 1.0 s a repeating spinner can show the same picture twice and pass for idle.
_PSMUX_WATCH_INTERVAL_S = 0.5

_T = TypeVar("_T")


async def _reaching_psmux(run: Callable[[], Awaitable[_T]]) -> _T:
    """Await *run*, one psmux command, until it reached the server; see ``mux_not_reached``."""
    for wait in MUX_CONNECT_WAITS_S:
        try:
            return await run()
        except terminal_module._TmuxCommandError as exc:
            # The error's own text also holds the command, with what a person typed.
            if not mux_not_reached(exc.detail):
                raise
        await asyncio.sleep(wait)
    return await run()


def psmux_executable() -> str:
    """Resolve psmux from ``PATH`` only (never the working directory), cached once found.

    Without psmux on ``PATH`` this returns the bare name, so a spawn fails as it always did.
    """
    found = psmux_on_path()
    return found if found is not None else "psmux"


def native_terminal_supported() -> bool:
    """Whether the platform can run its native terminal multiplexer."""
    return not IS_WINDOWS or psmux_on_path() is not None


# What signs the Copilot terminal in. Only its program needs them, and only at its start. On a
# passthrough connection the person's key is one of the headers.
_LAUNCH_SECRETS = (
    "COPILOT_GITHUB_TOKEN",
    "COPILOT_PROVIDER_API_KEY",
    "COPILOT_PROVIDER_HEADERS",
)

# Without it a psmux server keeps five idle shells ready (three panes and a second server with
# two) for windows that an Omnigent session never opens. An empty value counts as not set.
_NO_SPARES_ENV = "PSMUX_NO_WARM"

# psmux reports status 0 for every dead pane, so the launch wrapper records the program's own.
_PSMUX_EXIT_STATUS_FILE = "exit-status"

_PSMUX_CLEAN_ENV_SCRIPT = f"""\
import os
import subprocess
import sys

unset_count = int(sys.argv[1])
for name in sys.argv[2:unset_count + 2]:
    os.environ.pop(name, None)
status = subprocess.call(sys.argv[unset_count + 2:])
try:
    folder = os.path.dirname(__file__)
    with open(os.path.join(folder, "{_PSMUX_EXIT_STATUS_FILE}"), "w") as record:
        record.write(str(status))
except OSError:
    pass
raise SystemExit(status)
"""


def psmux_launch_env_unset(env_unset: Sequence[str], pane_env: Mapping[str, str]) -> list[str]:
    """Names the clean-env wrapper pops before starting the pane's program.

    psmux turns an absent ``CLAUDE_CONFIG_DIR`` into an empty string in panes, and
    Claude treats empty as an override and stops finding ``~/.claude``. The wrapper
    pops it unless the pane sets its own value, as a project-routed session does.
    Panes that unset nothing (no wrapper) are left alone.

    :param env_unset: The terminal's own names to unset, e.g. ``["CLAUDECODE"]``.
    :param pane_env: The environment the pane is spawned with.
    """
    names = list(env_unset)
    if names and not pane_env.get("CLAUDE_CONFIG_DIR") and "CLAUDE_CONFIG_DIR" not in names:
        names.append("CLAUDE_CONFIG_DIR")
    return names


PSMUX_OWNER_FILENAME = "psmux-owner.pid"


# Control-mode attach and reliable prompt pasting were validated on psmux 3.4; older releases
# left Claude prompts undelivered and panes dying, so say so where the user will see it.
MIN_PSMUX_VERSION = (3, 4, 0)
_PSMUX_VERSION = re.compile(r"(?:psmux|tmux) (\d+)\.(\d+)\.(\d+)")


def read_psmux_version() -> tuple[int, int, int] | None:
    """Read ``psmux -V``.

    :returns: The version, or ``None`` when the output has no version.
    :raises OSError: When psmux cannot be started.
    :raises subprocess.TimeoutExpired: When psmux does not answer in time.
    """
    output = subprocess.run(
        [psmux_executable(), "-V"], capture_output=True, text=True, timeout=5, check=False
    ).stdout
    match = _PSMUX_VERSION.search(output or "")
    if match is None:
        return None
    return (int(match[1]), int(match[2]), int(match[3]))


@functools.cache
def warn_if_psmux_outdated() -> tuple[int, int, int] | None:
    """Log once per process when psmux is missing or predates :data:`MIN_PSMUX_VERSION`.

    :returns: The detected version, or ``None`` when it cannot be read.
    """
    try:
        version = read_psmux_version()
    except FileNotFoundError:
        logger.warning(
            "Prerequisites need attention: psmux is not installed; native terminals are "
            "unavailable. Run `omni prerequisites --fix`"
        )
        return None
    except (OSError, subprocess.TimeoutExpired):
        return None
    if version is not None and version < MIN_PSMUX_VERSION:
        logger.warning(
            "Prerequisites need attention: psmux %s < %s; web terminals and prompt delivery "
            "to native agents are unreliable. Run `omni prerequisites --fix` "
            "(or: winget upgrade --id marlocarlo.psmux -e)",
            ".".join(map(str, version)),
            ".".join(map(str, MIN_PSMUX_VERSION)),
        )
    return version


def reap_orphaned_psmux_terminals() -> int:
    """Kill psmux servers whose proven-dead owner left them behind.

    :returns: The number of orphaned instance dirs reaped.
    """
    warn_if_psmux_outdated()
    reaped = 0
    prefix = terminal_module._TERMINAL_DIR_PREFIX
    for entry in terminal_module._terminals_tmp_root().glob(f"{prefix}*"):
        claim = owner_claim.read_owner_claim(entry, filename=PSMUX_OWNER_FILENAME)
        if claim is None or not owner_claim.owner_is_gone(
            claim, process_alive=terminal_module._process_alive
        ):
            continue
        try:
            result = subprocess.run(
                [psmux_executable(), "-S", str(entry / "psmux.sock"), "kill-server"],
                check=False,
                capture_output=True,
                timeout=terminal_module._REAP_KILL_TIMEOUT_S,
            )
        except (OSError, subprocess.TimeoutExpired):
            logger.warning("Could not reap psmux terminal %s; preserving it for retry", entry)
            continue
        # psmux prefixes tmux's messages, e.g. "psmux: no server running on <socket>".
        detail = result.stderr.decode(errors="replace").strip().removeprefix("psmux: ")
        if result.returncode != 0 and not terminal_module._tmux_reports_target_gone(detail):
            logger.warning("psmux orphan cleanup failed (rc=%s) for %s", result.returncode, entry)
            continue
        shutil.rmtree(entry, ignore_errors=True)
        if entry.exists():
            logger.warning("Could not remove reaped psmux terminal dir %s; will retry", entry)
            continue
        logger.warning(
            "orphan sweep reaped psmux terminal dir %s (owner pid %s no longer running)",
            entry.name,
            claim.pid,
        )
        reaped += 1
    return reaped


_WARM_SESSION = "__warm__"
_SPAWNER_ARGUMENT = re.compile(r"^(\d+):")


def _warm_spawner_pid(cmdline: list[str]) -> int | None:
    """Return the spawning server's pid of a psmux ``__warm__`` spare, or ``None``."""
    if "server" not in cmdline or _WARM_SESSION not in cmdline or "--spawner" not in cmdline:
        return None
    index = cmdline.index("--spawner") + 1
    match = _SPAWNER_ARGUMENT.match(cmdline[index]) if index < len(cmdline) else None
    return int(match.group(1)) if match else None


def _serves_omnigent_terminal(environ: Mapping[str, str]) -> bool:
    """Whether a psmux server's ``-S`` path, kept in its environment, is one of our sockets."""
    socket_path = PureWindowsPath(environ.get("PSMUX_SOCKET_PATH", ""))
    return socket_path.parent.name.startswith(terminal_module._TERMINAL_DIR_PREFIX)


def reap_orphaned_warm_servers() -> int:
    """Kill Omnigent's psmux ``__warm__`` spare servers whose spawning server has exited.

    psmux pre-starts one spare per server for fast new windows; when the server dies (a
    killed host or session) the spare is left running with nothing to serve. The user's own
    spares are left alone: a new session takes one over without changing its command line.

    :returns: The number of spares killed.
    """
    import psutil

    killed = 0
    for process in psutil.process_iter(["name", "cmdline"]):
        name = (process.info.get("name") or "").lower()
        spawner = _warm_spawner_pid(process.info.get("cmdline") or []) if "psmux" in name else None
        if spawner is None or psutil.pid_exists(spawner):
            continue
        try:
            if not _serves_omnigent_terminal(process.environ()):
                continue
            process.kill()
        except psutil.Error:
            continue
        logger.warning(
            "orphan sweep killed psmux spare %s (spawner %s exited)", process.pid, spawner
        )
        killed += 1
    return killed


class PsmuxTerminalInstance(TerminalInstance):
    """Terminal instance launched through psmux on native Windows."""

    backend_name: str = "psmux"
    # The active sandbox whose env allowlist filters the pane's inherited environment, as on
    # POSIX. Kept apart from ``sandbox_policy``, which also turns on terminal model access.
    pane_env_policy: SandboxPolicy | None = None

    @property
    def tmux_target(self) -> str:
        safe_name = "".join(ch if ch.isalnum() else "-" for ch in self.name)
        safe_key = "".join(ch if ch.isalnum() else "-" for ch in self.session_key)
        return f"omnigent-{safe_name}-{safe_key}-{abs(hash(self.private_dir)) & 0xFFFF:x}"

    def _tmux_base_cmd(self, path_env: str | None = None) -> list[str]:
        # psmux owns its config handling; PATH-specific tmux resolution does not apply.
        del path_env
        return [psmux_executable(), "-S", str(self.socket_path)]

    async def _tmux(self, *args: str) -> None:
        """Send a trailing ``;`` as typed: psmux keeps the backslash that tmux strips."""
        if args and args[0] == "send-keys" and args[-1].endswith("\\;"):
            args = (*args[:-1], args[-1][:-2] + ";")
        command = super()._tmux
        await _reaching_psmux(lambda: command(*args))

    async def _tmux_output(self, *args: str) -> str:
        command = super()._tmux_output
        return await _reaching_psmux(lambda: command(*args))

    def _next_watch_interval(
        self,
        interval: float,
        base_interval: float,
        *,
        woken: bool,
        hold_base_until: float,
        now: float,
        **quiet: Any,
    ) -> float:
        """Look at a pane that keeps changing twice a second.

        After a message or a person's key the first looks stay fast.
        """
        following = super()._next_watch_interval(
            interval,
            base_interval,
            woken=woken,
            hold_base_until=hold_base_until,
            now=now,
            **quiet,
        )
        if woken or now < hold_base_until:
            return following
        return max(following, _PSMUX_WATCH_INTERVAL_S)

    def _remember_exit_status(self, fields: str) -> None:
        """Take a dead pane's status from the launch wrapper's record, never from psmux.

        No record means unknown: the pane ran without the wrapper, or the wrapper
        was killed along with its program.
        """
        if fields.split()[:1] != ["1"]:
            return
        with contextlib.suppress(OSError, ValueError):
            record = self.private_dir / _PSMUX_EXIT_STATUS_FILE
            self._last_exit_status = int(record.read_text(encoding="ascii"))

    def _exit_status_is_pending(self, fields: str) -> bool:
        """The record is written before the pane dies; psmux's signal field is a placeholder."""
        self._remember_exit_status(fields.replace("|", " "))
        return False

    def _tmux_session_exists_sync(self) -> bool | None:
        """Ask ``list-panes`` too: psmux's ``has-session`` fails without saying why."""
        exists = super()._tmux_session_exists_sync()
        if exists is None:
            try:
                self._tmux_output_sync("list-panes", "-t", self.tmux_target)
            except terminal_module._TmuxTargetGoneError:
                return False
            except RuntimeError:
                return None
        return exists

    async def close(self) -> None:
        """Kill the server even after ``running`` dropped; the socket is never a file."""
        if not self.running:
            with contextlib.suppress(RuntimeError):
                await self._tmux("kill-server")
        await super().close()

    async def _launch_impl(self, *, cwd: Path | None = None) -> None:
        """Start the psmux session; upstream ``launch`` holds the lock and cleans up."""
        if self.running:
            return
        self._last_exit_snapshot = None
        self._last_exit_status = None
        self._last_exit_signal = None
        (self.private_dir / _PSMUX_EXIT_STATUS_FILE).unlink(missing_ok=True)
        effective_cwd = str(cwd or self.private_dir)
        try:
            launch_environment = self.lifecycle_trace.launch_environment(self.diagnostic_id)
        except Exception as exc:  # noqa: BLE001 - diagnostics cannot prevent launch.
            logger.debug("Terminal lifecycle correlation unavailable (%s)", type(exc).__name__)
            launch_environment = {}
        env = terminal_pane_environment(
            inherit_env=self.inherit_env,
            env=self.env,
            env_unset=self.env_unset,
            launch_environment=launch_environment,
            sandbox_policy=self.pane_env_policy,
        )

        executable = claude_terminal_program(self.command)
        command_args = self._wrap_program_status([executable, *self.args])
        wrapper_unset = psmux_launch_env_unset(self.env_unset, env)
        if wrapper_unset:
            wrapper_path = (self.private_dir / "launch.py").resolve()
            wrapper_path.write_text(_PSMUX_CLEAN_ENV_SCRIPT, encoding="utf-8")
            command_args = [
                sys.executable,
                "-I",
                str(wrapper_path),
                str(len(wrapper_unset)),
                *wrapper_unset,
                *command_args,
            ]
        launch = [
            "new-session",
            "-d",
            "-s",
            self.tmux_target,
            "-x",
            "80",
            "-y",
            "24",
            "-c",
            effective_cwd,
            # Panes inherit the server's environment; a psmux started in one keeps its own setting.
            "-e",
            f"{_NO_SPARES_ENV}={env.get(_NO_SPARES_ENV, '')}",
            "--",
            *command_args,
        ]
        base_cmd = self._tmux_base_cmd()
        if self.keep_alive_after_exit:
            # psmux does not accept tmux's multi-command ``;`` argv. Load the
            # option at server startup so even an immediately exiting CLI
            # leaves its final pane available for diagnostics.
            config_path = self.private_dir / "psmux.conf"
            config_path.write_text("set-option -gq remain-on-exit on\n", encoding="utf-8")
            base_cmd = [psmux_executable(), "-f", str(config_path), "-S", str(self.socket_path)]
        exec_started_at = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            *base_cmd,
            *launch,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            env={**env, _NO_SPARES_ENV: "1"},
        )
        try:
            _, stderr = await wait_for(proc.communicate(), _PSMUX_LAUNCH_TIMEOUT_S)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            with contextlib.suppress(Exception):
                await self._tmux("kill-server")
            raise RuntimeError(
                f"psmux launch timed out after {_PSMUX_LAUNCH_TIMEOUT_S:.0f}s"
            ) from None
        self.tmux_exec_ms = round((time.monotonic() - exec_started_at) * 1000)
        if proc.returncode != 0:
            raise RuntimeError(
                f"psmux launch failed (rc={proc.returncode}): "
                f"{stderr.decode(errors='replace').strip()}"
            )
        self.running = True
        self.launch_cwd = effective_cwd
        for name in _LAUNCH_SECRETS:
            if env.get(name):
                await self._forget_variable(name)

    async def _forget_variable(self, name: str) -> None:
        """Take *name* out of the environment that ``show-environment -g`` prints.

        The pane's program has its own copy since it started, and gets no second pane.
        """
        try:
            await self._tmux("set-environment", "-g", "-u", name)
        except RuntimeError as exc:
            # The session works; its program is already running with the variable.
            logger.warning("psmux still shows %s of %s: %s", name, self.name, exc)

    async def resize(self, *, cols: int, rows: int) -> None:
        """Resize the psmux pane when the browser terminal changes size."""
        if not self.running:
            raise RuntimeError("Terminal is not running")
        await self._tmux("resize-window", "-t", self.tmux_target, "-x", str(cols), "-y", str(rows))


class PsmuxTerminalMuxBackend:
    """Windows terminal backend using psmux as a tmux-compatible multiplexer."""

    @property
    def name(self) -> str:
        return "psmux"

    def validate_available(self) -> None:
        """Fail loudly when the psmux backend cannot run on this machine."""
        if not IS_WINDOWS:
            raise RuntimeError("psmux terminal backend is only supported on Windows")
        if psmux_on_path() is None:
            raise RuntimeError(
                "psmux is required for Omnigent-managed terminals on native Windows "
                "but was not found on PATH. Install psmux and restart the Omnigent "
                "host, or use WSL/Linux/macOS for the tmux terminal backend."
            )
        warn_if_psmux_outdated()

    def create(
        self,
        terminal_name: str,
        session_key: str,
        spec: TerminalEnvSpec,
        *,
        parent_os_env: OSEnvSpec | None = None,
        parent_environment: OSEnvironment | None = None,
        cwd_override: str | None = None,
        sandbox_override: str | None = None,
        conversation_link: str | None = None,
    ) -> tuple[TerminalInstance, Path]:
        self.validate_available()
        effective_os_env = build_terminal_os_env_spec(
            spec,
            parent_os_env_spec=parent_os_env,
            cwd_override=cwd_override,
            sandbox_override=sandbox_override,
        )
        private_dir = Path(tempfile.mkdtemp(prefix="omnigent-terminal-"))
        os_env: OSEnvironment | None = None
        try:
            owner_claim.write_owner_claim(private_dir, filename=PSMUX_OWNER_FILENAME)
            cwd = Path(effective_os_env.cwd or os.getcwd()).resolve()
            # Always back the terminal with an environment, as upstream tmux does: Claude
            # caller settings are composed through it.
            inherited_policy = None
            if parent_environment is not None and (
                spec.os_env is None or spec.os_env == "inherit"
            ):
                inherited_policy = getattr(parent_environment, "sandbox", None)
                parent_cwd = getattr(parent_environment, "cwd", None)
                if inherited_policy is not None and parent_cwd is not None:
                    inherited_policy = with_additional_read_roots(inherited_policy, [parent_cwd])
            os_env = create_os_environment(
                effective_os_env,
                sandbox_policy=inherited_policy,
                copy_on_write_environment=(
                    parent_environment.copy_on_write_environment if parent_environment else None
                ),
            )
            command = (
                spec.command
                or shutil.which("pwsh")
                or shutil.which("powershell.exe")
                or os.environ.get("COMSPEC")
                or "cmd.exe"
            )
            instance = PsmuxTerminalInstance(
                name=terminal_name,
                session_key=session_key,
                socket_path=private_dir / "psmux.sock",
                private_dir=private_dir,
                os_env=os_env,
                command=command,
                args=list(spec.args),
                env=dict(spec.env),
                env_unset=list(spec.env_unset),
                inherit_env=spec.inherit_env,
                conversation_link=conversation_link,
                scrollback=spec.scrollback,
                tmux_allow_passthrough=spec.tmux_allow_passthrough,
                tmux_start_on_attach=spec.tmux_start_on_attach,
                keep_alive_after_exit=spec.keep_alive_after_exit,
            )
            sandbox_spec = effective_os_env.sandbox
            if sandbox_spec is not None and sandbox_spec.type != "none":
                policy = getattr(os_env, "sandbox", None) or resolve_sandbox(effective_os_env, cwd)
                if policy.active:
                    instance.pane_env_policy = policy
        except BaseException:
            # Any failure after mkdtemp (including an unenforceable sandbox) leaves no dir behind.
            if os_env is not None:
                with contextlib.suppress(Exception):
                    os_env.close()
            shutil.rmtree(private_dir, ignore_errors=True)
            raise
        return instance, cwd
