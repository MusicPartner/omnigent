"""Windows checkout inference: shell calls name the checkout git ran in as a native path."""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from omnigent.runner import pr_observer

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows path semantics")


@pytest.mark.parametrize(
    ("tool_name", "tool_input", "cwd", "checkouts"),
    [
        pytest.param(
            "Bash",
            {"command": "cd sub && git push -q"},
            "C:\\work\\repo",
            ["C:\\work\\repo\\sub"],
            id="relative-cd",
        ),
        pytest.param(
            "Bash",
            {"command": "cd ../topic && git push"},
            "C:\\work\\repo",
            ["C:\\work\\topic"],
            id="parent-cd",
        ),
        pytest.param(
            "Bash",
            {"command": "git -C D:/other/repo push"},
            "C:\\work\\repo",
            ["D:\\other\\repo"],
            id="git-dash-C-other-drive",
        ),
        pytest.param(
            "Bash",
            {"command": 'cd "C:\\work\\wt" && git push'},
            "D:\\start",
            ["C:\\work\\wt"],
            id="quoted-backslash-cd",
        ),
        pytest.param(
            "exec_command",
            {"cmd": "git push", "workdir": "topic"},
            "C:\\work",
            ["C:\\work\\topic"],
            id="codex-workdir",
        ),
    ],
)
def test_windows_shell_calls_infer_the_checkout_git_ran_in(
    monkeypatch: pytest.MonkeyPatch,
    tool_name: str,
    tool_input: dict[str, object],
    cwd: str,
    checkouts: list[str],
) -> None:
    from omnigent.runner import pr_resource

    inferred: list[tuple[str, str]] = []
    monkeypatch.setattr(pr_resource, "infer_checkout_pr", lambda *call: inferred.append(call))
    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(pr_observer, "_lookup_pool", pool)
        pr_observer.observe_tool_completion(
            "conv_infer", tool_name=tool_name, arguments=tool_input, result={}, cwd=cwd
        )
    assert inferred == [("conv_infer", checkout) for checkout in checkouts]
