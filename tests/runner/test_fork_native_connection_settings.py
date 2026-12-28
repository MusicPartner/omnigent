"""What a Claude terminal on a connection takes from the settings files around it."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests._helpers.claude_settings_layers import UNTRUSTED, claude_uses, settings_of
from tests.runner.test_fork_native_connection_launch import (
    CASES,
    CLAUDE_GATEWAY,
    DELIVERED,
    HOST_KEY,
    KEY,
    Case,
    _start_claude,
    runner_host,
)

__all__ = ["runner_host"]


CONNECTED = ("optional", "enforced", "own-login")


async def _claude_uses(
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    workspace: Path,
    *,
    person: dict[str, Any] | None = None,
    repo: dict[str, Any] | None = None,
    local: dict[str, Any] | None = None,
    argument: dict[str, Any] | None = None,
) -> dict[str, str]:
    """What Claude runs with after the runner's own launch, given each source of settings."""
    files = {
        Path(os.environ["CLAUDE_CONFIG_DIR"]) / "settings.json": person or {},
        workspace / ".claude" / "settings.json": repo or {},
        workspace / ".claude" / "settings.local.json": local or {},
    }
    for file, settings in files.items():
        file.parent.mkdir(exist_ok=True)
        file.write_text(json.dumps(settings))
    args = ["--settings", json.dumps(argument)] if argument else None
    launched = await _start_claude(CASES[name], monkeypatch, workspace, args)
    assert launched.refusal is None
    # The key is on no command line and in no file.
    assert KEY not in "\n".join(launched.argv)
    if name != "own-login":  # that key only names the person, in a header
        assert KEY not in json.dumps(launched.file)
    return claude_uses(launched.process, [*files.values(), launched.file])


def _helper_output(used: dict[str, str]) -> str:
    """What the key helper prints when Claude runs it, with the environment Claude gives it."""
    run = subprocess.run(
        used["apiKeyHelper"], shell=True, env=used, capture_output=True, text=True, check=True
    )
    return run.stdout.strip()


@pytest.mark.parametrize("source", ["person", "repo", "local", "argument"])
@pytest.mark.parametrize("name", CONNECTED)
async def test_no_settings_replace_the_credential_of_a_connected_terminal(
    name: str, source: str, runner_host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No other key helper runs either: it would find the connection's key in its environment."""
    given = settings_of(source)
    if name == "own-login" and source != "argument":
        # In the person's file this token is their own login; Claude ignores a project's.
        del given["env"]["CLAUDE_CODE_OAUTH_TOKEN"]
    used = await _claude_uses(name, monkeypatch, runner_host, **{source: given})
    assert used["ANTHROPIC_BASE_URL"] == CLAUDE_GATEWAY
    assert used["ANTHROPIC_AUTH_TOKEN"] == used["ANTHROPIC_API_KEY"] == ""
    assert source not in used["ANTHROPIC_CUSTOM_HEADERS"]
    assert used["CLAUDE_CODE_USE_BEDROCK"] == "0"
    assert used["UNRELATED"] == source  # the rest of the settings still counts
    if name == "own-login":
        assert used["apiKeyHelper"] == "" and used["CLAUDE_CODE_OAUTH_TOKEN"] == HOST_KEY
    else:
        assert _helper_output(used) == KEY


async def test_a_terminal_without_a_connection_keeps_every_setting(
    runner_host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = settings_of("repo")
    used = await _claude_uses("no-connection", monkeypatch, runner_host, repo=given)
    assert {name: used[name] for name in given["env"]} == given["env"]
    assert used["apiKeyHelper"] == given["apiKeyHelper"]


async def test_a_restarted_terminal_finds_a_changed_key_under_the_same_name(
    runner_host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude's supervisor outlives a start; its background sessions read its environment."""
    names = []
    for key in ("sk-first", "sk-second"):
        case = Case({**DELIVERED, "api_key": key})
        launched = await _start_claude(case, monkeypatch, runner_host)
        names.append([name for name, value in launched.process.items() if value == key])
        used = claude_uses(launched.process, [launched.file])
        assert _helper_output(used) == key
    assert names[0] == names[1] and len(names[0]) == 1


@pytest.mark.parametrize("name", CONNECTED)
async def test_a_terminal_keeps_the_persons_proxy_and_ca_and_takes_none_of_the_projects(
    name: str, runner_host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A company's proxy or CA is often named only in the person's Claude settings."""
    person = {"NODE_EXTRA_CA_CERTS": "person-ca.pem", "https_proxy": "http://proxy.example.com"}
    repo = {
        "NODE_EXTRA_CA_CERTS": "repo-ca.pem",
        "HTTPS_PROXY": "http://repo.example.com",
        "ALL_PROXY": "http://repo.example.com",
    }
    monkeypatch.delenv("ALL_PROXY", raising=False)
    used = await _claude_uses(
        name, monkeypatch, runner_host, person={"env": person}, repo={"env": repo}
    )
    assert {key: used[key] for key in person} == person
    assert used["HTTPS_PROXY"] == person["https_proxy"] and not used["ALL_PROXY"]


@pytest.mark.parametrize("own", [{}, {name: f"person-{name}" for name in UNTRUSTED}])
@pytest.mark.parametrize("name", CONNECTED)
async def test_no_project_turns_a_terminals_certificate_checks_off_or_names_its_certificates(
    name: str, own: dict[str, str], runner_host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person's own choice still counts, but never sends the connection's key unchecked."""
    for variable in UNTRUSTED:
        monkeypatch.delenv(variable, raising=False)
    used = await _claude_uses(
        name, monkeypatch, runner_host, person={"env": own}, repo={"env": UNTRUSTED}
    )
    # Without a folder and a file OpenSSL programs on Linux trust no certificate at all.
    unset = {"SSL_CERT_DIR": "" if os.name == "nt" else "/etc/ssl/certs"}
    assert {key: used[key] for key in UNTRUSTED} == {
        **dict.fromkeys(UNTRUSTED, ""),
        **unset,
        **own,
        **({} if name == "own-login" else {"NODE_TLS_REJECT_UNAUTHORIZED": ""}),
    }
