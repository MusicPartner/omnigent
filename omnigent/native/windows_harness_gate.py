"""Which harnesses Windows refuses, and the reason it gives.

Whether psmux is installed is a separate check,
``omnigent.terminals.psmux.native_terminal_supported``.
"""

from __future__ import annotations

import dataclasses
import functools
import re
from collections.abc import Callable
from typing import Any, LiteralString, cast

from omnigent._platform import IS_WINDOWS
from omnigent.errors import ErrorCode, HarnessConfigurationError, OmnigentError

# Harnesses whose terminal does not start on Windows. Most paste with an untargeted
# ``load-buffer``, and a psmux buffer belongs to a session; the others are not supported
# there. To enable one, remove its name here and restore its Windows code
# (git log -S <name>_native -- omnigent/_fork).
WINDOWS_REFUSED_TERMINALS: frozenset[str] = frozenset(
    {
        "antigravity",
        "cursor",
        "devin",
        "goose",
        "hermes",
        "kimi",
        "kiro",
        "opencode",
        "pi",
        "qwen",
    }
)
# Of those, the harnesses that do not start without a terminal either.
_REFUSED_WITHOUT_TERMINAL = frozenset({"pi", "qwen"})

_BASE_ALIASES: dict[str, str] = {"agy": "antigravity"}


class HarnessRefusedError(HarnessConfigurationError):
    """Windows cannot run the harness; the reason also reaches a chat whose turn fails."""

    def __init__(self, reason: str) -> None:
        """:param reason: The text of :func:`harness_unavailable_reason`."""
        # Omnigent's own text with a harness name in it, so it is no literal.
        super().__init__(cast(LiteralString, reason))
        self.code = ErrorCode.HARNESS_NOT_CONFIGURED


def harness_unavailable_reason(harness: str, *, windows: bool | None = None) -> str | None:
    """Return why *harness* cannot run on Windows, or ``None`` when it can.

    :param harness: A harness id or alias, e.g. ``"cursor-native"`` or ``"pi"``.
    :param windows: Whether the host is native Windows (default: this module's ``IS_WINDOWS``,
        read at call time); POSIX always returns ``None``.
    """
    if not (IS_WINDOWS if windows is None else windows):
        return None
    from omnigent.harness_aliases import canonicalize_harness
    from omnigent.native.native_coding_agents import native_coding_agent_for_harness

    name = harness.strip().lower()
    name = canonicalize_harness(name) or name
    base = name.removesuffix("-native").removeprefix("native-")
    in_terminal = base != name
    base = _BASE_ALIASES.get(base, base)
    if base not in (WINDOWS_REFUSED_TERMINALS if in_terminal else _REFUSED_WITHOUT_TERMINAL):
        return None
    agent = native_coding_agent_for_harness(f"{base}-native")
    subject = agent.display_name if agent else base.capitalize()
    if base not in _REFUSED_WITHOUT_TERMINAL:
        subject = f"The {subject} terminal"
    return f"{subject} is not available on Windows yet. Choose another agent."


def no_form_reason(harness: str) -> str | None:
    """Return why Windows runs *harness* neither with nor without a terminal, else ``None``.

    :param harness: A name without ``-native``, e.g. ``"kiro"``, which only has a terminal.
    """
    from omnigent.harness_plugins import harness_modules

    forms = {harness, f"{harness}-native"} & harness_modules().keys()
    if forms and all(map(harness_unavailable_reason, forms)):
        return harness_unavailable_reason(f"{harness}-native")
    return None


# Install commands that need a Unix shell or Homebrew.
_POSIX_INSTALL = re.compile(r"\| (?:ba)?sh$|^brew ")


def windows_install_hint(key: str, shown: str | None = None) -> str | None:
    """Return how to install *key*'s program on Windows, where its own command cannot run.

    :param key: An install key, e.g. ``"goose"``.
    :param shown: The text to replace, which may name another step than the install.
    :returns: ``None`` off Windows, and for a command that also works there.
    """
    from omnigent.onboarding.fork_harness_cli import windows_installer_argv
    from omnigent.onboarding.harness_install import harness_install_spec

    spec = harness_install_spec(key) if IS_WINDOWS else None
    command = spec.install_hint or "" if spec else ""
    if spec is None or not _POSIX_INSTALL.search(command):
        return None
    if shown is not None and command not in shown:
        return None
    if argv := windows_installer_argv(spec.binary):
        return f"Install with `{argv[-1]}`"
    return f"Omnigent knows no Windows install command. Install `{spec.binary}` yourself."


def wrap_harness_setup_hint(
    original: Callable[[str | None], str],
) -> Callable[[str | None], str]:
    """Name why Windows cannot run a harness where upstream suggests an install.

    Readiness answers a bare ``False`` for both reasons below, so the launch refusal would
    otherwise tell the user to install a CLI that may well be there.

    :param original: Upstream's ``harness_setup_hint``.
    """

    @functools.wraps(original)
    def harness_setup_hint(harness: str | None) -> str:
        from omnigent.harness_aliases import NATIVE_HARNESSES, canonicalize_harness

        canonical = canonicalize_harness(harness)
        if canonical is not None and (reason := harness_unavailable_reason(canonical)):
            return reason.rstrip(".")
        if IS_WINDOWS and canonical in NATIVE_HARNESSES:
            from omnigent.cli_invocation import cli_invocation
            from omnigent.terminals.psmux import native_terminal_supported

            if not native_terminal_supported():
                return (
                    "psmux was not found on PATH: run "
                    f"`{cli_invocation(name='omni')} prerequisites --fix` on that host"
                )
        return original(harness)

    return harness_setup_hint


def wrap_missing_harness_cli(original: Callable[..., Any], module: Any) -> Callable[..., Any]:
    """Report a refused harness as one that cannot start, whether its CLI is there or not.

    A parent agent that starts a sub-agent quotes the install hint, and a launch with an
    inference binding asks nothing else.

    :param original: Upstream's ``missing_harness_cli``.
    """

    @functools.wraps(original)
    def missing_harness_cli(harness: str, timeout: float | None = None) -> Any:
        reason = harness_unavailable_reason(harness)
        spec = module.required_cli_for_harness(harness) if reason else None
        if spec is None:
            return original(harness, timeout)
        return dataclasses.replace(spec, package=None, install_hint=f"no install helps. {reason}")

    return missing_harness_cli


def wrap_create_check(original: Callable[..., Any]) -> Callable[..., Any]:
    """Add the reason to a create that a Windows host refuses; it only reports "not ready"."""

    @functools.wraps(original)
    async def validate_create_harness_readiness(*, harness: str | None, **kwargs: Any) -> None:
        try:
            await original(harness=harness, **kwargs)
        except OmnigentError as exc:
            from omnigent.server.windows_host_shell import host_runs_powershell

            # A child on its parent's runner has no host of its own.
            host_id = kwargs["host_id"] or getattr(kwargs.get("parent"), "host_id", None)
            reason = harness_unavailable_reason(harness or "", windows=True)
            if (
                reason is None
                or exc.code != ErrorCode.HARNESS_NOT_CONFIGURED
                or not host_runs_powershell(host_id)
            ):
                raise
            text = f"{exc.message} That host runs Windows, where no install helps: {reason}"
            raise OmnigentError(text, code=exc.code) from exc

    return validate_create_harness_readiness


def wrap_configured_map(original: Callable[[], dict[str, Any]]) -> Callable[[], dict[str, Any]]:
    """Mark each harness Windows cannot run, for ``web/src/lib/forkUnavailableHarnesses.ts``."""

    @functools.wraps(original)
    def configured_harness_map() -> dict[str, Any]:
        harnesses = original()
        refused = filter(harness_unavailable_reason, harnesses)
        # Not False: the host probes everything again as soon as a False entry reads as ready,
        # which an unknown name always does.
        return {**harnesses, **{f"unavailable:{name}": True for name in refused}}

    return configured_harness_map


def wrap_setup_step(original: Callable[..., Any], harness: str) -> Callable[..., Any]:
    """In ``omni setup``, give the reason instead of offering an install that is refused.

    A program that is there stays manageable: a person's own ACP agent can use its sign-in.
    """

    @functools.wraps(original)
    def step(*family: str) -> None:
        from omnigent.onboarding.harness_install import harness_cli_installed
        from omnigent.onboarding.interactive import console

        key = family[0] if family else harness
        # A family's page also holds its credentials, which need no program.
        reason = harness_unavailable_reason(key) or (None if family else windows_install_hint(key))
        if reason is None or harness_cli_installed(key.removesuffix("-native")):
            original(*family)
        else:
            console.print(f"  {reason}")

    return step


def wrap_normalize_extra_args(
    original: Callable[..., tuple[str, ...]],
) -> Callable[..., tuple[str, ...]]:
    """Refuse a launch command Windows cannot run, before it creates a session.

    Every ``run_<name>_native`` reads its arguments here first, so one check covers the
    command, ``run --harness`` and a resume.

    :param original: Upstream's ``normalize_extra_args``.
    """

    @functools.wraps(original)
    def normalize_extra_args(*, legacy_param: str, **kwargs: Any) -> tuple[str, ...]:
        reason = harness_unavailable_reason(f"{legacy_param.removesuffix('_args')}-native")
        if reason:
            import click

            raise click.ClickException(reason)
        return original(legacy_param=legacy_param, **kwargs)

    return normalize_extra_args


def wrap_resolve_hook(original: Callable[..., Any]) -> Callable[..., Any]:
    """Give a harness Windows cannot run a terminal hook that fails with the gate's reason.

    :param original: Upstream's ``resolve_hook``.
    """

    @functools.wraps(original)
    def resolve_hook(provider: Any, hook: str) -> Any:
        harness = f"{provider.key}-native"
        if hook != "auto_create_terminal" or harness_unavailable_reason(harness) is None:
            return original(provider, hook)

        async def refuse(_ctx: Any) -> None:
            ensure_harness_available(harness)

        return refuse

    return resolve_hook


def ensure_harness_available(harness: str) -> None:
    """Fail a start with the gate's reason when *harness* cannot run on Windows.

    :param harness: A harness id or alias, e.g. ``"cursor-native"`` or ``"pi"``.
    :raises HarnessRefusedError: Carrying the reason text.
    """
    reason = harness_unavailable_reason(harness)
    if reason:
        raise HarnessRefusedError(reason)


def wrap_pi_version_floor(original: Callable[..., None]) -> Callable[..., None]:
    """Do not ask for a newer Pi where Pi is refused in any version.

    :param original: Upstream's ``check_pi_cli_version_floor``.
    """

    @functools.wraps(original)
    def check_pi_cli_version_floor(version: tuple[int, int, int]) -> None:
        if harness_unavailable_reason("pi") is None:
            original(version)

    return check_pi_cli_version_floor


def wrap_opencode_terminal(original: Callable[..., Any]) -> Callable[..., Any]:
    """Refuse the terminal that ``/clear`` starts without asking for the terminal hook.

    :param original: Upstream's ``_auto_create_opencode_terminal``.
    """

    @functools.wraps(original)
    async def _auto_create_opencode_terminal(*args: Any, **kwargs: Any) -> Any:
        ensure_harness_available("opencode-native")
        return await original(*args, **kwargs)

    return _auto_create_opencode_terminal
