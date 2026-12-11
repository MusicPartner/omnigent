"""Fork-owned git SSH broker tests."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from omnigent.inner.datamodel import GitSshBinding
from omnigent.inner.git_ssh import (
    GitSshDenied,
    start_git_ssh_broker,
)
from tests.inner.test_git_ssh import (
    _POSIX_IDENTITY_FILE,
    _POSIX_KNOWN_HOSTS_FILE,
)


def test_git_ssh_broker_rejects_unsupported_platform_or_empty_bindings(
    tmp_path: Path,
) -> None:
    if sys.platform == "win32":
        binding = GitSshBinding(
            host="git.example.test",
            port=22,
            username="git",
            repository="org/repo.git",
            operations=frozenset({"fetch"}),
            identity_file=_POSIX_IDENTITY_FILE,
            known_hosts_file=_POSIX_KNOWN_HOSTS_FILE,
        )
        with pytest.raises(GitSshDenied, match="requires a Unix sandbox backend"):
            start_git_ssh_broker([binding], tmp_path)
    else:
        with pytest.raises(ValueError, match="at least one binding"):
            start_git_ssh_broker([], tmp_path)
