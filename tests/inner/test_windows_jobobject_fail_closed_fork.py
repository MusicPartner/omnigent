"""The Job Object backend refuses to continue when containment cannot be set up."""

from __future__ import annotations

import pytest

from omnigent.inner import windows_jobobject_sandbox as jobs
from omnigent.inner.sandbox import SandboxPolicy

# Each failing call, with the handles closed on the way out (100 the job, 200 the process).
_FAILURES = [
    ("CreateJobObjectW", []),
    ("SetInformationJobObject", [100]),
    ("OpenProcess", [100]),
    ("AssignProcessToJobObject", [100, 200]),
]


class _FakeKernel32:
    """Succeeds for every call except ``failing``; records closed handles."""

    def __init__(self, failing: str) -> None:
        self.failing = failing
        self.closed: list[int] = []

    def _call(self, name: str, result: int) -> int:
        return 0 if name == self.failing else result

    def CreateJobObjectW(self, *_args: object) -> int:
        return self._call("CreateJobObjectW", 100)

    def SetInformationJobObject(self, *_args: object) -> int:
        return self._call("SetInformationJobObject", 1)

    def OpenProcess(self, *_args: object) -> int:
        return self._call("OpenProcess", 200)

    def AssignProcessToJobObject(self, *_args: object) -> int:
        return self._call("AssignProcessToJobObject", 1)

    def CloseHandle(self, handle: object) -> int:
        self.closed.append(int(getattr(handle, "value", handle)))
        return 1


def _policy() -> SandboxPolicy:
    return SandboxPolicy(
        backend_type="windows_jobobject",
        active=True,
        read_roots=None,
        write_roots=[],
        write_files=[],
        allow_network=True,
    )


@pytest.mark.parametrize(("failing", "closed"), _FAILURES)
def test_failed_containment_raises_instead_of_running_uncontained(
    monkeypatch: pytest.MonkeyPatch, failing: str, closed: list[int]
) -> None:
    fake = _FakeKernel32(failing)
    monkeypatch.setattr(jobs, "_kernel32", lambda: fake)
    monkeypatch.setattr(jobs, "_get_last_error", lambda: 5)
    backend = jobs.WindowsJobObjectSandboxBackend()
    with pytest.raises(OSError, match=f"{failing} failed for pid 1234") as error:
        backend.post_spawn(_policy(), 1234)
    assert error.value.errno == 5
    assert "refusing to run the process without Job Object containment" in str(error.value)
    # No handle leaks, whichever step fails.
    assert fake.closed == closed


def test_successful_containment_returns_the_job_handle(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeKernel32("")
    monkeypatch.setattr(jobs, "_kernel32", lambda: fake)
    handle = jobs.WindowsJobObjectSandboxBackend().post_spawn(_policy(), 1234)
    assert handle is not None
    assert fake.closed == [200]  # only the process handle; the job stays open
    handle.close()
    assert fake.closed == [200, 100]


def test_docstring_does_not_promise_resource_limits() -> None:
    assert "CPU/memory ceilings" not in (jobs.__doc__ or "")
