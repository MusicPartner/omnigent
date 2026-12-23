"""Windows transport tests for omnigent.tools.local (framed stdout responses)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from omnigent.spec.types import LocalToolInfo, SandboxConfig
from omnigent.tools.base import ToolContext
from omnigent.tools.local import (
    _MAX_RESPONSE_BYTES,
    LocalPythonTool,
    _read_stdout_response,
    load_local_python_tools,
)


@pytest.fixture(autouse=True)
def _clean_container_runtime_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure OMNIGENT_CONTAINER_RUNTIME never leaks from the host environment."""
    monkeypatch.delenv("OMNIGENT_CONTAINER_RUNTIME", raising=False)


def _write_decorated_tool(
    tools_dir: Path,
    filename: str,
    *,
    func_name: str = "echo_tool",
    body: str = "return f'result: {value}'",
    extra_decoration: str = "",
    additional_funcs: str = "",
) -> None:
    """
    Write a Python file that defines a single ``@tool`` function.

    :param tools_dir: The ``tools/python/`` directory to write into.
    :param filename: File name, e.g. ``"echo_tool.py"``.
    :param func_name: The decorated function's name, e.g. ``"echo_tool"``.
    :param body: The body of the function (one or more statements
        separated by ``\\n    `` for the 4-space function indent).
        Must include a ``return``.
    :param extra_decoration: e.g. ``"(strict=False)"`` to apply
        ``@tool(strict=False)``. Default is bare ``@tool``.
    :param additional_funcs: Optional extra Python source appended
        below the primary function (used to test multi-tool files
        and load-error scenarios).
    """
    tools_dir.mkdir(parents=True, exist_ok=True)
    # Write the source verbatim with explicit indentation — no
    # textwrap.dedent gymnastics. The body parameter is inserted
    # with a 4-space prefix to land inside the function.
    body_lines = body.split("\n")
    indented_body = "\n".join(f"    {line}" for line in body_lines)
    code = (
        '"""Test tool."""\n'
        "from omnigent_client import tool\n"
        "\n"
        "\n"
        f"@tool{extra_decoration}\n"
        f"def {func_name}(value: str) -> str:\n"
        '    """A test tool."""\n'
        f"{indented_body}\n"
        "\n"
        f"{additional_funcs}\n"
    )
    (tools_dir / filename).write_text(code)


@pytest.fixture
def tool_ctx() -> ToolContext:
    """A ToolContext for invoke() that doesn't need real workspace state."""
    return ToolContext(task_id="task_test", agent_id="ag_test", workspace=None)


def _make_tool(
    tmp_path: Path,
    *,
    has_inline_deps: bool = False,
    inline_deps: list[str] | None = None,
    container_image: str | None = None,
    docker_image: str | None = None,
    container_runtime: str | None = None,
    srt_available: bool = False,
    uv_available: bool = False,
    sandbox_enabled: bool = True,
) -> LocalPythonTool:
    """Build a :class:`LocalPythonTool` for command-construction tests."""
    py_dir = tmp_path / "tools" / "python"
    _write_decorated_tool(py_dir, "demo.py", func_name="demo")
    info = LocalToolInfo(
        name="demo",
        path="tools/python/demo.py",
        language="python",
        has_inline_deps=has_inline_deps,
        inline_deps=inline_deps,
    )
    sandbox_kwargs: dict[str, Any] = {
        "container_image": container_image,
        "docker_image": docker_image,
    }
    if container_runtime is not None:
        sandbox_kwargs["container_runtime"] = container_runtime
    sandbox_config = SandboxConfig(**sandbox_kwargs)
    tools = load_local_python_tools(
        [info],
        tmp_path,
        sandbox_config=sandbox_config,
        srt_available=srt_available,
        uv_available=uv_available,
        sandbox_enabled=sandbox_enabled,
    )
    return tools[0]


@pytest.mark.parametrize("use_uv", [False, True], ids=["plain", "uv"])
def test_invoke_unicode_with_debug_stdout(
    tmp_path: Path,
    tool_ctx: ToolContext,
    monkeypatch: pytest.MonkeyPatch,
    use_uv: bool,
) -> None:
    """Real plain/uv processes preserve results independently of debug output."""
    if use_uv and shutil.which("uv") is None:
        pytest.skip("uv is required for the real uv transport case")
    py_dir = tmp_path / "tools" / "python"
    _write_decorated_tool(
        py_dir, "echo_tool.py", body="print('synthetic debug output')\nreturn value"
    )
    info = LocalToolInfo(name="echo_tool", path="tools/python/echo_tool.py", language="python")
    tool = load_local_python_tools([info], tmp_path, srt_available=False, uv_available=use_uv)[0]
    if use_uv:
        info.has_inline_deps = True
        info.inline_deps = []
        monkeypatch.setenv("UV_NO_PROJECT", "1")
        monkeypatch.setenv("UV_NO_CONFIG", "1")
        monkeypatch.setenv("UV_NO_SYNC", "1")
        monkeypatch.setenv("UV_OFFLINE", "1")
        monkeypatch.setenv("UV_PYTHON", sys.executable)
        monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
        monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
        assert tool._build_command(state_root=None)[:3] == ["uv", "run", "--"]
    value = '😀 café "quoted" %SYNTHETIC% a&b\nsecond line'
    assert tool.invoke(json.dumps({"value": value}), tool_ctx) == value
    assert not tool._live_procs


@pytest.mark.parametrize("extra_bytes", [0, 1])
def test_stdout_response_enforces_logical_byte_limit(extra_bytes: int) -> None:
    overhead = len(b'{"result":""}')
    value = "x" * (_MAX_RESPONSE_BYTES - overhead + extra_bytes)
    payload = json.dumps({"result": value}, separators=(",", ":")).encode()
    result = _read_stdout_response(b"debug\n__AP_RESPONSE__:" + payload + b"\n", 0, b"")
    assert result == ("Error: tool response exceeds the 1 MiB limit" if extra_bytes else value)


def test_stdout_response_limit_counts_utf8_bytes_not_characters() -> None:
    value = "😀" * (_MAX_RESPONSE_BYTES // 4)
    payload = json.dumps({"result": value}, ensure_ascii=False).encode("utf-8")
    assert len(payload) > _MAX_RESPONSE_BYTES
    assert len(payload.decode("utf-8")) < _MAX_RESPONSE_BYTES
    assert _read_stdout_response(b"__AP_RESPONSE__:" + payload, 0, b"") == (
        "Error: tool response exceeds the 1 MiB limit"
    )


@pytest.mark.parametrize(
    ("windows", "container", "srt", "enabled", "expected"),
    [
        (True, None, False, True, "stdout"),
        (False, None, False, True, "fd3"),
        (False, "synthetic-image", False, True, "stdout"),
        (False, None, True, True, "stdout"),
        (False, None, True, False, "fd3"),
    ],
)
def test_local_tool_transport_preserves_platform_and_wrapper_selection(
    tmp_path: Path,
    tool_ctx: ToolContext,
    monkeypatch: pytest.MonkeyPatch,
    windows: bool,
    container: str | None,
    srt: bool,
    enabled: bool,
    expected: str,
) -> None:
    tool = _make_tool(
        tmp_path, container_image=container, srt_available=srt, sandbox_enabled=enabled
    )
    monkeypatch.setattr("omnigent.tools.local.IS_WINDOWS", windows)
    monkeypatch.setattr(tool, "_invoke_stdout", lambda *args, **kwargs: "stdout")
    monkeypatch.setattr(tool, "_invoke_subprocess", lambda *args, **kwargs: "fd3")
    assert tool.invoke(json.dumps({"value": "synthetic"}), tool_ctx) == expected


def _run_runner_with_request(tool_path: Path, tool_name: str, arguments: dict) -> dict:
    """The stdout-framed form of the helper in ``test_local.py``, which reads fd 3.

    ``tests/_fork_platform_markers.py`` puts this one in its place on Windows.
    """
    runner = Path(__file__).parent.parent.parent / "omnigent" / "tools" / "_runner.py"
    request = json.dumps(
        {"module_path": str(tool_path), "tool_name": tool_name, "arguments": arguments}
    ).encode()
    completed = subprocess.run(
        [sys.executable, str(runner)],
        input=request,
        capture_output=True,
        env={**os.environ, "_AP_RESPONSE_MODE": "stdout"},
        timeout=10,
    )
    records = [
        line.removeprefix(b"__AP_RESPONSE__:")
        for line in completed.stdout.splitlines()
        if line.startswith(b"__AP_RESPONSE__:")
    ]
    assert len(records) == 1, (completed.stdout, completed.stderr)
    return json.loads(records[0])
