"""The Copilot sign-in and BYOK providers of this host, for the Harnesses card (fork feature).

The Copilot SDK (``copilot``) and the Copilot CLI (``acp:copilot-cli``) share one account
family, reported under both keys in the ``providers`` kind. The probe reads file
metadata, the Windows credential store's target names and environment presence flags.
It starts no CLI and makes no network call. The one secret it resolves is a ``keychain:``
token that ``omnigent setup`` stored, to see that it is there; the value is dropped.

The row a session signs in with is marked as used: a token variable that reaches the
runner, else the github.com login the CLI used last. No other row is marked. A token that
``omnigent setup`` stored is a row of its own, for the harness without a terminal only: it
overrides both there. The row says how it is stored, never the reference or the token.

A GitHub sign-in in ``apps.json`` or ``hosts.json`` is the one passthrough reads
(:mod:`omnigent.runner.copilot_github_token`). A sign-in from the credential store or
the environment is labelled as one passthrough cannot use.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import re
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from omnigent._fork.patches import Patch, register
from omnigent.errors import OmnigentError
from omnigent.runner.copilot_github_token import find_copilot_sign_in

_logger = logging.getLogger(__name__)

COPILOT_ACCOUNT_HARNESSES = ("copilot", "acp:copilot-cli")
_TOKEN_ENV_VARS = ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")
# Credential Manager targets the Copilot CLI writes, e.g. "https://github.com:<login>.copilot-cli".
_STORE_PREFIX = "https://github.com:"
_STORE_SUFFIXES = (":github.copilot-cli", ".copilot-cli")  # the longer suffix first
_STORE_FILTER = _STORE_PREFIX + "*"
_ERROR_NOT_FOUND = 1168
_MAX_PROVIDERS_BYTES = 256 * 1024
_NOT_PASSTHROUGH = "passthrough cannot use it"
# Added to the ``auth_type`` of the row sessions sign in with: the server keeps only
# ``id``, ``label`` and ``auth_type`` of a row (:mod:`omnigent.harness_accounts`).
_USED_BY_SESSIONS = "used by sessions"
_SETUP_TOKEN_ID = "github:setup-token"
# Longest name, type or login shown in a label; a providers.json name can be arbitrarily long.
_MAX_LABEL_TEXT = 64

# "$NAME" or "${NAME}" in an inline token setting.
_ENV_REFERENCE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")

TargetLister = Callable[[str], list[str]]


def _store_login(target: str) -> str | None:
    """The GitHub login a Copilot CLI credential-store target names, or ``None``."""
    if not target.startswith(_STORE_PREFIX):
        return None
    rest = target[len(_STORE_PREFIX) :]
    for suffix in _STORE_SUFFIXES:
        if rest.endswith(suffix) and len(rest) > len(suffix):
            return rest[: -len(suffix)]
    return None


def _store_logins(list_targets: TargetLister) -> list[str]:
    """Logins with a Copilot CLI entry in the credential store; a store error reads as none."""
    try:
        targets = list_targets(_STORE_FILTER)
    except OSError:
        _logger.debug("Copilot credential store listing failed", exc_info=True)
        return []
    logins: list[str] = []
    for target in targets:
        login = _store_login(target)
        if login is not None and login not in logins:
            logins.append(login)
    return logins


def windows_credential_targets(name_filter: str) -> list[str]:
    """Target names of the Windows Credential Manager entries matching *name_filter*.

    Only the names are copied out. The store also returns each secret blob; it is never read.

    :param name_filter: A target-name prefix ending in ``*``, e.g. ``"https://github.com:*"``.
    :raises OSError: The store could not be listed.
    """
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    # ctypes.WinDLL and get_last_error exist only on Windows; the type checker runs on Linux.
    win_ctypes = cast(Any, ctypes)

    class _Credential(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.c_void_p),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    entries_type = ctypes.POINTER(ctypes.POINTER(_Credential))
    advapi32 = win_ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredEnumerateW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(entries_type),
    ]
    advapi32.CredEnumerateW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None
    count = wintypes.DWORD()
    entries = entries_type()
    if not advapi32.CredEnumerateW(name_filter, 0, ctypes.byref(count), ctypes.byref(entries)):
        error = win_ctypes.get_last_error()
        if error == _ERROR_NOT_FOUND:
            return []
        raise OSError(error, "CredEnumerateW failed")
    try:
        return [entries[index].contents.TargetName or "" for index in range(count.value)]
    finally:
        advapi32.CredFree(entries)


def _providers_path(environ: Mapping[str, str], home: Path) -> Path:
    """The BYOK file: ``COPILOT_PROVIDERS_CONFIG``, else ``providers.json`` in the Copilot home."""
    override = environ.get("COPILOT_PROVIDERS_CONFIG")
    if override:
        return Path(override)
    copilot_home = environ.get("COPILOT_HOME")
    return (Path(copilot_home) if copilot_home else home / ".copilot") / "providers.json"


def _host_of(url: str) -> str | None:
    """The host name of *url* without scheme, port, path, query or userinfo."""
    try:
        host = urlsplit(url if "://" in url else "//" + url).hostname
    except ValueError:
        return None
    return host or None


def _named_entries(data: object) -> list[tuple[str | None, dict[str, Any]]]:
    """Provider objects of a ``providers.json`` list, a ``providers`` list, or a name-keyed map."""
    if isinstance(data, list):
        raw: list[tuple[str | None, object]] = [(None, entry) for entry in data]
    elif isinstance(data, dict):
        inner = data.get("providers", data)
        if isinstance(inner, list):
            raw = [(None, entry) for entry in inner]
        elif isinstance(inner, dict):
            raw = list(inner.items())
        else:
            return []
    else:
        return []
    return [(name, entry) for name, entry in raw if isinstance(entry, dict)]


def _clip(text: str) -> str:
    """*text* shortened to the label bound, with ``...`` marking the cut."""
    if len(text) <= _MAX_LABEL_TEXT:
        return text
    return text[: _MAX_LABEL_TEXT - 3] + "..."


def _first_text(entry: Mapping[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        value = entry.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _byok_rows(path: Path) -> list[dict[str, str]]:
    """One row per BYOK provider: name, type and host, and whether a key is set. Never the key."""
    try:
        if path.stat().st_size > _MAX_PROVIDERS_BYTES:
            return []
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return []
    rows: list[dict[str, str]] = []
    for position, (key_name, entry) in enumerate(_named_entries(data)):
        name = _clip(_first_text(entry, ("name",)) or key_name or "")
        provider_type = _first_text(entry, ("type", "providerType", "provider_type"))
        provider_type = _clip(provider_type) if provider_type else None
        base_url = _first_text(entry, ("baseUrl", "base_url", "baseURL", "url", "endpoint"))
        host = _host_of(base_url) if base_url else None
        key_set = _first_text(entry, ("apiKey", "bearerToken", "api_key", "key")) is not None
        parts = [part for part in (name, provider_type, host) if part]
        rows.append(
            {
                "id": f"byok:{name or position}",
                "label": " · ".join(parts) or "Copilot provider",
                "auth_type": "api_key" if key_set else "no_key",
            }
        )
    return rows


def _setup_token_source(session_env: Mapping[str, str]) -> str | None:
    """How ``omnigent setup`` stored a token that sessions resolve, or ``None``.

    Only the kind of source leaves this function: the reference can be the token itself, so
    neither it nor an error about it is reported or logged.
    """
    from omnigent.onboarding.copilot_auth import (
        copilot_github_token_configured,
        copilot_github_token_ref,
    )
    from omnigent.util.env_credentials import env_names_with_omnigent_prefix

    try:
        ref = copilot_github_token_ref()
        if ref is None:
            return None
        if ref.startswith("keychain:"):
            return "in the secret store" if copilot_github_token_configured() else None
    except (OSError, ValueError, OmnigentError) as exc:
        _logger.debug("Stored Copilot token not checked: %s", type(exc).__name__)
        return None
    if ref.startswith("env:"):
        names = [ref[len("env:") :]]
    else:
        names = _ENV_REFERENCE.findall(ref)
    if not names:
        return "in the config file"
    resolves = all(
        any(session_env.get(alias) for alias in env_names_with_omnigent_prefix(name))
        for name in names
    )
    return "from an environment variable" if resolves else None


def copilot_account(
    *,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    list_targets: TargetLister | None = None,
    with_setup_token: bool = False,
) -> dict[str, Any]:
    """The Copilot account of this host as a ``providers`` account. Never a secret.

    Sessions run in the filtered runner environment, so token variables are read from
    that one, not from the host's own.

    :param environ: One environment for the host and its sessions (default: ``os.environ``
        for the host, :func:`runner_env` for the token variables).
    :param home: The user's home directory (default ``Path.home()``).
    :param list_targets: Lists Credential Manager targets by filter (default: Windows store).
    :param with_setup_token: Also report a token ``omnigent setup`` stored.
    """
    env: Mapping[str, str] = os.environ if environ is None else environ
    home_dir = Path.home() if home is None else home
    lister = windows_credential_targets if list_targets is None else list_targets
    rows: list[dict[str, str]] = []

    # The login comes from the entry whose token passthrough sends.
    sign_in = find_copilot_sign_in(env, home=home_dir)
    if sign_in is not None:
        login = sign_in.login
        rows.append(
            {
                "id": f"github:{sign_in.file_name}",
                "label": f"GitHub account {_clip(login)}" if login else "GitHub sign-in",
                "auth_type": sign_in.file_name,
            }
        )
    # Imported here: both load asyncio, which loading the patches must not.
    from omnigent._fork.acp_launch_settings import runner_env
    from omnigent.onboarding.copilot_cli_login import copilot_cli_login_user

    session_env = runner_env() if environ is None else environ
    variable = next((name for name in _TOKEN_ENV_VARS if session_env.get(name)), None)
    # Without a token variable, the Copilot CLI signs in as the account it used last.
    last_used = (copilot_cli_login_user("github.com") or "").casefold()
    for login in sorted(_store_logins(lister), key=lambda name: name.casefold() != last_used):
        auth_type = f"credential store, {_NOT_PASSTHROUGH}"
        if variable is None and login.casefold() == last_used:
            auth_type = f"{auth_type}, {_USED_BY_SESSIONS}"
        rows.append(
            {
                "id": f"github:credential-store:{login}",
                "label": f"GitHub account {_clip(login)}",
                "auth_type": auth_type,
            }
        )
    if variable is not None:
        rows.append(
            {
                "id": f"github:env:{variable}",
                "label": f"GitHub sign-in ({variable})",
                "auth_type": f"environment, {_NOT_PASSTHROUGH}, {_USED_BY_SESSIONS}",
            }
        )

    source = _setup_token_source(session_env) if with_setup_token else None
    if source is not None:
        rows.append(
            {
                "id": _SETUP_TOKEN_ID,
                "label": "GitHub token stored by omnigent setup",
                "auth_type": source,
            }
        )

    rows.extend(_byok_rows(_providers_path(env, home_dir)))
    endpoint = env.get("COPILOT_PROVIDER_BASE_URL")
    if endpoint:
        host = _host_of(endpoint)
        rows.append(
            {
                "id": "env:COPILOT_PROVIDER_BASE_URL",
                "label": f"Environment endpoint · {host}" if host else "Environment endpoint",
                "auth_type": "environment",
            }
        )
    return {"kind": "providers", "providers": rows}


def _with_copilot_account(original: Callable[..., Any], _module: object) -> object:
    @functools.wraps(original)
    def probe_harness_account(harness: str, *args: Any, **kwargs: Any) -> Any:
        if harness not in COPILOT_ACCOUNT_HARNESSES:
            return original(harness, *args, **kwargs)
        return copilot_account(with_setup_token=harness == "copilot")

    return probe_harness_account


def _with_copilot_keys(original: tuple[str, ...], _module: object) -> tuple[str, ...]:
    return (*original, *COPILOT_ACCOUNT_HARNESSES)


register(
    Patch(
        "omnigent.onboarding.harness_accounts",
        "probe_harness_account",
        _with_copilot_account,
        "31886a0d8bd9590a",
        "report the Copilot sign-in and BYOK providers for the copilot harnesses",
    )
)
register(
    Patch(
        "omnigent.host.connect",
        "HARNESS_ACCOUNT_KEYS",
        _with_copilot_keys,
        None,
        "probe the Copilot account family on each host account refresh",
    )
)
