"""A host workspace read that needs the session's runner answers 503 runner_required."""

from __future__ import annotations

import pytest

from omnigent import workspace_fs
from omnigent._fork.windows_misc import _runner_required_is_offline
from omnigent.runtime.filesystem_registry import GitStatusUnavailable, RunnerRequired
from omnigent.server.routes import _host_filesystem
from omnigent.workspace_runner_required import wrap_runner_required


def _failing(cause: Exception):
    def read(session_id: str) -> None:
        try:
            raise cause
        except GitStatusUnavailable as exc:
            raise workspace_fs.WorkspaceReaderError(500, "git_status_failed", exc.reason) from exc

    return read


def test_runner_required_becomes_a_503() -> None:
    read = wrap_runner_required(_failing(RunnerRequired("runner asleep")), workspace_fs)

    with pytest.raises(workspace_fs.WorkspaceReaderError) as raised:
        read("conv_1")

    assert (raised.value.status, raised.value.code) == (503, "runner_required")
    assert str(raised.value) == "runner asleep"


def test_other_git_failures_stay_500() -> None:
    read = wrap_runner_required(_failing(GitStatusUnavailable("git timed out")), workspace_fs)

    with pytest.raises(workspace_fs.WorkspaceReaderError) as raised:
        read("conv_1")

    assert (raised.value.status, raised.value.code) == (500, "git_status_failed")


def test_success_passes_through() -> None:
    read = wrap_runner_required(lambda session_id: {"session": session_id}, workspace_fs)

    assert read("conv_1") == {"session": "conv_1"}


@pytest.mark.parametrize(
    ("status", "code", "raised_type"),
    [
        (503, "runner_required", _host_filesystem.HostFsUnavailableError),
        (500, "git_status_failed", _host_filesystem.HostFsError),
        (404, "not_found", _host_filesystem.HostFsError),
    ],
)
async def test_the_server_reads_runner_required_as_an_offline_runner(
    status: int, code: str, raised_type: type[Exception]
) -> None:
    async def host_answer(**kwargs: object) -> None:
        raise _host_filesystem.HostFsError(status, code, "from the host")

    read = _runner_required_is_offline(host_answer, _host_filesystem)

    with pytest.raises(raised_type, match="from the host"):
        await read(op="changes")
