"""Fork tests: the thread-pool watchdog names the worker's own frame on every platform."""

from __future__ import annotations

import os
import sysconfig
from collections.abc import Callable
from types import FrameType

from omnigent.util import thread_pool_watchdog as watchdog

_UNRESOLVED_STDLIB = sysconfig.get_paths()["stdlib"]


def _compiled(filename: str, source: str, name: str, **scope: object) -> Callable[..., str]:
    """Define *name* from *source* so its frames report *filename*."""
    namespace: dict[str, object] = dict(scope)
    exec(compile(source, filename, "exec"), namespace)
    function = namespace[name]
    assert callable(function)
    return function


def _locate_through(*filenames: str) -> str:
    """Call through one frame per filename, outermost first, and locate the innermost."""
    callee = _compiled(
        filenames[-1],
        "import sys\ndef layer(callback):\n    return callback(sys._getframe())\n",
        "layer",
    )
    for filename in reversed(filenames[:-1]):
        callee = _compiled(
            filename, "def layer(callback):\n    return callee(callback)\n", "layer", callee=callee
        )

    def locate(frame: FrameType) -> str:
        return watchdog._worker_location(frame)

    return callee(locate)


def test_stdlib_frames_under_the_unresolved_install_path_are_skipped() -> None:
    """A stdlib reached through a linked Python folder still counts as stdlib.

    Frame filenames keep the unresolved spelling (uv links ``cpython-3.12-...`` to the
    patch-versioned folder), so comparing them only with the resolved root reported
    ``threading.py in wait`` instead of the job's own frame.
    """
    location = _locate_through(
        "/opt/app/worker_job.py", os.path.join(_UNRESOLVED_STDLIB, "threading.py")
    )

    assert location == "worker_job.py:2 in layer"


def test_package_locations_use_forward_slashes() -> None:
    """Package-relative locations read ``omnigent/x.py`` whatever the host separator."""
    location = _locate_through(
        "/opt/app/worker_job.py", watchdog._PACKAGE_ROOT + os.path.join("runtime", "inner.py")
    )

    assert location == "omnigent/runtime/inner.py:3 in layer"
