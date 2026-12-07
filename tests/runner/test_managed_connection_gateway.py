"""A launch with a delivered connection reaches a fake gateway with its key and model.

The fake gateway is a local OpenAI- and Anthropic-compatible endpoint that records the
Authorization header and model it receives. A stand-in harness process, started with the
environment the runner builds for the session, calls it, so the test shows what a harness
would send and that the user's own ambient key variables never reach it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import tomllib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from omnigent.project_connections import ambient_credentials_to_strip
from omnigent.runner.managed_connection_delivery import (
    CODEX_PROVIDER_ID,
    DeliveredConnection,
    claude_env,
    codex_config_overrides,
    codex_env,
)

KEY = "sk-gateway-1234567890abcdef"
AMBIENT = {
    "ANTHROPIC_API_KEY": "sk-ant-ambient-user-key",
    "ANTHROPIC_AUTH_TOKEN": "ambient-user-token",
    "CLAUDE_CODE_OAUTH_TOKEN": "ambient-oauth",
    "OPENAI_API_KEY": "sk-openai-ambient-user-key",
    "CODEX_API_KEY": "sk-codex-ambient-user-key",
}


class _Gateway(HTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.seen: list[dict[str, str]] = []


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(  # type: ignore[attr-defined]
            {
                "path": self.path,
                "authorization": self.headers.get("Authorization", ""),
                "x_api_key": self.headers.get("x-api-key", ""),
                "model": body.get("model", ""),
            }
        )
        payload = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def gateway() -> Iterator[_Gateway]:
    server = _Gateway()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def _connection(gateway: _Gateway, route: str) -> DeliveredConnection:
    return DeliveredConnection(
        "c" * 32,
        f"http://127.0.0.1:{gateway.server_port}{route}",
        KEY,
        ({"id": "fast"}, {"id": "main", "default": True}),
    )


def _launch_env(family: str, delivered: dict[str, str]) -> dict[str, str]:
    """The runner's environment for a routed session: ambient keys stripped, key delivered."""
    stripped = ambient_credentials_to_strip(family)
    env = {k: v for k, v in AMBIENT.items() if k not in stripped or k in delivered}
    env.update(delivered)
    return env


# A stand-in harness: reads only its environment and calls the gateway the way the CLI would.
_CLAUDE_HARNESS = """
import json, os, urllib.request
headers = {"Content-Type": "application/json"}
token = os.environ.get("ANTHROPIC_AUTH_TOKEN")
if token:
    headers["Authorization"] = "Bearer " + token
if os.environ.get("ANTHROPIC_API_KEY"):
    headers["x-api-key"] = os.environ["ANTHROPIC_API_KEY"]
request = urllib.request.Request(
    os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages",
    json.dumps({"model": os.environ["ANTHROPIC_MODEL"]}).encode(),
    headers,
)
urllib.request.urlopen(request).read()
"""

_CODEX_HARNESS = """
import json, os, sys, urllib.request
base_url, env_key, model = sys.argv[1:4]
request = urllib.request.Request(
    base_url + "/responses",
    json.dumps({"model": model}).encode(),
    {"Content-Type": "application/json", "Authorization": "Bearer " + os.environ[env_key]},
)
urllib.request.urlopen(request).read()
"""


def _run(script: str, env: dict[str, str], *args: str) -> None:
    # SYSTEMROOT keeps sockets working on Windows; the harness sees no other inherited variable.
    env = {**env, **{k: os.environ[k] for k in ("SYSTEMROOT",) if k in os.environ}}
    subprocess.run([sys.executable, "-I", "-c", script, *args], env=env, check=True, timeout=60)


def test_claude_launch_sends_the_delivered_key_and_model(gateway: _Gateway) -> None:
    connection = _connection(gateway, "/anthropic")
    env = _launch_env("claude", claude_env(connection))
    _run(_CLAUDE_HARNESS, env)
    assert gateway.seen == [
        {
            "path": "/anthropic/v1/messages",
            "authorization": f"Bearer {KEY}",
            "x_api_key": "",
            "model": "main",
        }
    ]
    # No ambient key of the user's is in what the harness was started with.
    assert not {env.get(name) for name in ambient_credentials_to_strip("claude")} & set(
        AMBIENT.values()
    )


def test_codex_launch_sends_the_delivered_key_and_model(gateway: _Gateway) -> None:
    connection = _connection(gateway, "/openai/v1")
    overrides = dict(o.partition("=")[::2] for o in codex_config_overrides(connection))
    provider = tomllib.loads(f"v = {overrides[f'model_providers.{CODEX_PROVIDER_ID}']}")["v"]
    model = tomllib.loads(f"v = {overrides['model']}")["v"]
    env = _launch_env("codex", codex_env(connection))
    _run(_CODEX_HARNESS, env, provider["base_url"], provider["env_key"], model)
    assert gateway.seen == [
        {
            "path": "/openai/v1/responses",
            "authorization": f"Bearer {KEY}",
            "x_api_key": "",
            "model": "main",
        }
    ]
    assert not {env.get(name) for name in ambient_credentials_to_strip("codex")} & set(
        AMBIENT.values()
    )


def test_without_the_stripping_the_ambient_key_would_win_over_nothing(gateway: _Gateway) -> None:
    """The control: the ambient key is what a harness would send if it were not stripped."""
    env = {
        **AMBIENT,
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{gateway.server_port}",
        "ANTHROPIC_MODEL": "main",
    }
    _run(_CLAUDE_HARNESS, env)
    assert gateway.seen[0]["authorization"] == "Bearer ambient-user-token"
    assert gateway.seen[0]["x_api_key"] == AMBIENT["ANTHROPIC_API_KEY"]
